"""工具定义与执行辅助逻辑。

可以把这个文件看成 agent 的能力白名单：模型能申请哪些动作、这些动作
如何做参数校验，以及最终如何执行，都是在这里定义的。
"""

import re
import shutil
import subprocess
from collections import namedtuple
from functools import partial

from . import shell as shell_lib
from .workspace import IGNORED_PATH_NAMES

# write_file / patch_file 不许写进这两个目录：快照跳过它们，写了也看不出改动；
# .git 里的 hooks、config（比如 core.fsmonitor）还能让之后的 git 命令执行任意程序，
# Bale 自己每轮都会跑 git status。.bale 存的是 Bale 自己的会话、运行记录和记忆。
# 比较时不分大小写，macOS 默认文件系统上 .GIT/config 就是 .git/config。
PROTECTED_WRITE_DIRS = {".git", ".bale"}

# run_shell 的风险分三级：
# - read：确定不改工作区的单条命令，不需要审批；
# - write：其余所有命令，走正常审批；
# - danger：破坏性命令，参数校验阶段直接拒绝，auto 模式也不放行。
# 只读白名单故意写得很保守，判断不了的都归到 write。
# run_shell 不检查写入目标；.git 控制文件的变更由 tool_executor 在执行后报告为 git_control_changed。
SHELL_RISK_READ = "read"
SHELL_RISK_WRITE = "write"
SHELL_RISK_DANGER = "danger"

# file 不在里面：file -C -m x 会写出 x.mgc。
READ_ONLY_COMMANDS = {"ls", "cat", "head", "tail", "wc", "pwd", "grep", "stat", "which"}
# Windows cmd builtins that are read-only when used as bare single commands.
# We deliberately keep this tiny: a command like "dir > out.txt" is caught by the
# shell-control-token check (redirection => write) upstream. "echo" is not listed
# because it is ambiguous: cmd uses it for prompt feedback, but the existing
# test suite treats it as a write-level command under approval_policy=never.
WINDOWS_READ_ONLY_COMMANDS = {"dir", "type"}
READ_ONLY_GIT_SUBCOMMANDS = {"status", "diff", "log", "show"}
# rg/find 用白名单比黑名单安全：新版本新增的执行类参数不会自动变成只读。
# 代价是少见的正常参数也要走审批，但不会被拦。rg 的 --pre、--pre-glob、
# --hostname-bin、--hyperlink-format、-z/--search-zip 可能涉及外部程序，
# -f/--file 和 --ignore-file 可指定额外文件，都不放进白名单。--pretty 和 -p 只改变输出格式。
RG_FLAGS = frozenset("""
    -i -S -s -w -x -v -n -N -l -c -o -F -H -I -L -u -U -P -q -b -0 -a -p
    --ignore-case --smart-case --case-sensitive --word-regexp --line-regexp --invert-match
    --line-number --no-line-number --files-with-matches --files-without-match --count
    --count-matches --only-matching --fixed-strings --with-filename --no-filename --follow
    --unrestricted --multiline --pcre2 --quiet --hidden --no-ignore --no-ignore-vcs
    --no-heading --heading --vimgrep --json --files --type-list --stats --trim --column
    --byte-offset --null --no-messages --binary --text --crlf --sort-files --no-config --pretty
""".split())
RG_VALUE_OPTIONS = frozenset("""
    -e --regexp -g --glob --iglob -t --type -T --type-not -A --after-context -B --before-context
    -C --context -m --max-count -d --max-depth --max-filesize -M --max-columns --sort --sortr
    --color --colors -r --replace -j --threads -E --encoding --field-match-separator --path-separator
    --context-separator --field-context-separator
""".split())
FIND_FLAGS = frozenset("""
    -empty -readable -writable -executable -print -print0 -ls -prune -not ! -a -and -o -or
    ( ) , -depth -xdev -mount -follow -true -false -nouser -nogroup -quit
""".split())
FIND_VALUE_OPTIONS = frozenset("""
    -name -iname -path -ipath -wholename -iwholename -regex -iregex -type -xtype -maxdepth
    -mindepth -size -mtime -mmin -atime -amin -ctime -cmin -newer -perm -user -group
    -links -inum -samefile -printf
""".split())
# 这些参数会让本来只读的命令写文件或执行别的程序。
WRITING_ARGUMENT_PREFIXES = ("-delete", "-exec", "-ok", "-fprint", "--output", "--pre")
# 出现这些符号就可能串联、重定向或替换出别的命令，不能只看第一个词。
SHELL_CONTROL_TOKENS = (";", "&", "|", ">", "<", "`", "$(", "\n")
DANGEROUS_SHELL_PATTERNS = (
    r"\bsudo\b",
    r"\brm\s+(-\w+\s+)*-\w*[rf]\w*\s+(-\w+\s+)*(/|~|\$HOME|\*)(\s|$)",
    r"\bmkfs(\.\w+)?\b",
    r"\bdd\b[^\n]*\bof=/dev/",
    r"\b(curl|wget)\b[^\n]*\|\s*(ba|z)?sh\b",
    r"\bgit\s+push\b[^\n]*\s(--force|-f)\b",
    r":\(\)\s*\{",
    r">\s*/dev/sd",
    r"\bchmod\s+-R\s+777\s+/",
    r"\b(shutdown|reboot)\b",
)


def _rg_is_read_only(arguments):
    args = iter(arguments)
    for arg in args:
        if arg == "--":
            break
        if arg.startswith("--"):
            option, equals, _ = arg.partition("=")
            if option in RG_VALUE_OPTIONS:
                if not equals and next(args, None) is None:
                    return False
            elif option not in RG_FLAGS:
                return False
        elif arg.startswith("-"):
            for index, letter in enumerate(arg[1:], start=1):
                option = "-" + letter
                if option in RG_VALUE_OPTIONS:
                    # 短选项的剩余字符都是值；没有剩余字符时才取下一个参数。
                    if index == len(arg) - 1 and next(args, None) is None:
                        return False
                    break
                if option not in RG_FLAGS:
                    return False
    return True


def _find_is_read_only(arguments):
    args = iter(arguments)
    before_paths = True
    for arg in args:
        if before_paths and arg in {"-H", "-L", "-P"}:
            continue
        before_paths = False
        if arg in FIND_VALUE_OPTIONS or re.fullmatch(r"-newer[aBcm][aBcmt]", arg):
            if next(args, None) is None:
                return False
        elif arg.startswith("-") and arg not in FIND_FLAGS:
            return False
    return True


ShellToken = namedtuple("ShellToken", "value bare op")
_SHELL_OPERATOR = re.compile(r"\|\||&&|&>>|&>|;;|<<<|<<-|<<|<>|<&|>>|>\||>&|[|&;()<>\n]")


def _shell_tokens(text):
    """value 是去掉引用后的词，bare 保留引号外的原文；控制符和重定向符单独成词。"""
    tokens = []
    value = []
    bare = []
    quote = None
    i = 0
    while i < len(text):
        char = text[i]
        if quote is None:
            operator = _SHELL_OPERATOR.match(text, i)
            if operator or char in " \t":
                if value:
                    word = "".join(value)
                    # 紧贴重定向符的未引用数字是文件描述符，不属于命令的位置参数。
                    if not (operator and char in "<>" and value == bare and re.fullmatch(r"[0-9]+", word)):
                        tokens.append(ShellToken(word, "".join(bare), False))
                    value.clear()
                    bare.clear()
                if operator:
                    op = operator.group()
                    tokens.append(ShellToken(op, op, True))
                    i = operator.end()
                else:
                    i += 1
                continue
            if char == "#" and not value:
                i = text.find("\n", i)
                if i == -1:
                    break
                continue
            if char in "'\"":
                quote = char
                value.append("")  # 空引号也会开始一个词。
                i += 1
                continue
        elif char == quote:
            quote = None
            i += 1
            continue

        if char == "\\" and quote != "'":
            if i + 1 == len(text):
                raise ValueError("命令末尾的反斜杠缺少后续字符")
            following = text[i + 1]
            if quote is None or following in '$`"\\\n':
                if following != "\n":
                    value.append(following)
                    if quote is None:
                        bare.extend((char, following))
                i += 2
                continue
        value.append(char)
        if quote is None:
            bare.append(char)
        i += 1

    if quote is not None:
        raise ValueError("引号未闭合")
    if value:
        tokens.append(ShellToken("".join(value), "".join(bare), False))
    return tokens


def classify_shell_command(command):
    text = str(command).strip()
    if any(re.search(pattern, text) for pattern in DANGEROUS_SHELL_PATTERNS):
        return SHELL_RISK_DANGER
    if any(token in text for token in SHELL_CONTROL_TOKENS):
        return SHELL_RISK_WRITE
    try:
        tokens = _shell_tokens(text)
    except ValueError:
        return SHELL_RISK_WRITE
    # shell 会在分类后展开未加引号的大括号和通配符，生成新的命令选项。
    # ~ 只在词首展开（HEAD~1 不会），词首的 ~ 由下面的 _may_leave_workspace 判成 write。
    if any(char in "{}*?[\\" for token in tokens for char in token.bare):
        return SHELL_RISK_WRITE
    if not any(not token.op for token in tokens):
        return SHELL_RISK_WRITE
    parts = [token.value for token in tokens]
    # 只读命令免审批，但 run_shell 不走路径检查，所以参数里指向工作区外的一律交给审批。
    if any(_may_leave_workspace(part) for part in parts[1:]):
        return SHELL_RISK_WRITE
    if parts[0] == "rg":
        return SHELL_RISK_READ if _rg_is_read_only(parts[1:]) else SHELL_RISK_WRITE
    if parts[0] == "find":
        return SHELL_RISK_READ if _find_is_read_only(parts[1:]) else SHELL_RISK_WRITE
    if any(part.startswith(WRITING_ARGUMENT_PREFIXES) for part in parts[1:]):
        return SHELL_RISK_WRITE
    if parts[0] == "git":
        return SHELL_RISK_READ if len(parts) > 1 and parts[1] in READ_ONLY_GIT_SUBCOMMANDS else SHELL_RISK_WRITE
    candidate_read = READ_ONLY_COMMANDS | WINDOWS_READ_ONLY_COMMANDS
    return SHELL_RISK_READ if parts[0] in candidate_read else SHELL_RISK_WRITE

def _may_leave_workspace(argument):
    value = argument.split("=", 1)[1] if argument.startswith("-") and "=" in argument else argument
    if "$" in value or value.startswith(("/", "~")):
        return True
    return ".." in re.split(r"[/:]", value)


BASE_TOOL_SPECS = {
    "list_files": {
        "schema": {"path": "str='.'"},
        "risky": False,
        "description": "List files in the workspace.",
    },
    "read_file": {
        "schema": {"path": "str", "start": "int=1", "end": "int=200"},
        "risky": False,
        "description": "Read a UTF-8 file by line range.",
    },
    "search": {
        "schema": {"pattern": "str", "path": "str='.'"},
        "risky": False,
        "description": "Search the workspace with rg or a simple fallback.",
    },
    "run_shell": {
        "schema": {"command": "str", "timeout": "int=20"},
        "risky": True,
        "description": "Run a shell command in the repo root. Read-only commands skip approval; destructive commands are blocked.",
    },
    "write_file": {
        "schema": {"path": "str", "content": "str"},
        "risky": True,
        "description": "Write a text file.",
    },
    "patch_file": {
        "schema": {"path": "str", "old_text": "str", "new_text": "str"},
        "risky": True,
        "description": "Replace one exact text block in a file.",
    },
}

DELEGATE_TOOL_SPEC = {
    "schema": {"task": "str", "max_steps": "int=3"},
    "risky": False,
    "description": "Ask a bounded read-only child agent to investigate.",
}


def legal_tool_names():
    return set(BASE_TOOL_SPECS) | {"delegate"}

TOOL_EXAMPLES = {
    "list_files": '<tool>{"name":"list_files","args":{"path":"."}}</tool>',
    "read_file": '<tool>{"name":"read_file","args":{"path":"README.md","start":1,"end":80}}</tool>',
    "search": '<tool>{"name":"search","args":{"pattern":"binary_search","path":"."}}</tool>',
    "run_shell": '<tool>{"name":"run_shell","args":{"command":"uv run --with pytest python -m pytest -q","timeout":20}}</tool>',
    "write_file": '<tool name="write_file" path="binary_search.py"><content>def binary_search(nums, target):\n    return -1\n</content></tool>',
    "patch_file": '<tool name="patch_file" path="binary_search.py"><old_text>return -1</old_text><new_text>return mid</new_text></tool>',
    "delegate": '<tool>{"name":"delegate","args":{"task":"inspect README.md","max_steps":3}}</tool>',
}


def build_tool_registry(context):
    # 工具不是动态发现的，而是显式注册的。
    # 这样模型看到的是一个有边界、可审计的动作集合。
    tools = {
        name: {**spec, "run": partial(_TOOL_RUNNERS[name], context)}
        for name, spec in BASE_TOOL_SPECS.items()
    }
    # 子 agent 是刻意做成受限能力的：一旦深度耗尽，
    # 就连 delegate 这个工具都不再暴露给模型。
    if context.depth < context.max_depth:
        tools["delegate"] = {**DELEGATE_TOOL_SPEC, "run": partial(tool_delegate, context)}
    return tools


_SCHEMA_TYPES = {"str": "string", "int": "integer", "bool": "boolean"}


def tool_json_schema(name, tool):
    """把 bale 的简写 schema 翻译成原生 tool calling 需要的 JSON Schema。

    简写里 `"int=1"` 表示整数、默认值 1、可选；`"str"` 没有默认值，就是必填。
    MCP 这类外部工具自带 JSON Schema（input_schema），直接用。
    """
    if tool.get("input_schema"):
        return {"name": name, "description": tool["description"], "input_schema": tool["input_schema"]}
    properties = {}
    required = []
    for field, spec in tool["schema"].items():
        type_name, has_default, default = str(spec).partition("=")
        prop = {"type": _SCHEMA_TYPES.get(type_name.strip(), "string")}
        if has_default:
            default = default.strip().strip("'\"")
            prop["default"] = int(default) if prop["type"] == "integer" and default.lstrip("-").isdigit() else default
        else:
            required.append(field)
        properties[field] = prop
    return {
        "name": name,
        "description": tool["description"],
        "input_schema": {"type": "object", "properties": properties, "required": required},
    }


_JSON_TYPE_CHECKS = {
    "string": lambda value: isinstance(value, str),
    "integer": lambda value: isinstance(value, int) and not isinstance(value, bool),
    "number": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool),
    "boolean": lambda value: isinstance(value, bool),
    "array": lambda value: isinstance(value, list),
    "object": lambda value: isinstance(value, dict),
}


def validate_against_schema(input_schema, args):
    """外部工具的通用参数校验：必填字段存在、顶层字段类型对得上。

    只查最常见的错误，深层结构交给工具自己报错。
    """
    if not isinstance(args, dict):
        raise ValueError("arguments must be an object")
    missing = [field for field in input_schema.get("required", []) if field not in args]
    if missing:
        raise ValueError(f"missing required arguments: {', '.join(missing)}")
    for field, prop in (input_schema.get("properties") or {}).items():
        check = _JSON_TYPE_CHECKS.get(prop.get("type"))
        if field in args and check and not check(args[field]):
            raise ValueError(f"argument {field} must be {prop.get('type')}")


def tool_example(name):
    return TOOL_EXAMPLES.get(name, "")


def _reject_protected_write(context, path):
    for part in path.relative_to(context.root).parts:
        name = part.casefold()
        if name in PROTECTED_WRITE_DIRS:
            message = f"path is inside a protected directory: {name}"
            if name == ".bale":
                message += "; bale's own state lives here, and skills under .bale/skills/ must be created by the user"
            raise ValueError(message)


def validate_tool(context, name, args):
    args = args or {}

    if name == "list_files":
        path = context.path(args.get("path", "."))
        if not path.is_dir():
            raise ValueError("path is not a directory")
        return

    if name == "read_file":
        path = context.path(args["path"])
        if not path.is_file():
            raise ValueError("path is not a file")
        start = int(args.get("start", 1))
        end = int(args.get("end", 200))
        if start < 1 or end < start:
            raise ValueError("invalid line range")
        return

    if name == "search":
        pattern = str(args.get("pattern", "")).strip()
        if not pattern:
            raise ValueError("pattern must not be empty")
        context.path(args.get("path", "."))
        return

    if name == "run_shell":
        command = str(args.get("command", "")).strip()
        if not command:
            raise ValueError("command must not be empty")
        timeout = int(args.get("timeout", 20))
        if timeout < 1 or timeout > 120:
            raise ValueError("timeout must be in [1, 120]")
        risk = classify_shell_command(command)
        if risk == SHELL_RISK_DANGER:
            raise ValueError("dangerous command is blocked")
        return

    if name == "write_file":
        path = context.path(args["path"])
        _reject_protected_write(context, path)
        if path.exists() and path.is_dir():
            raise ValueError("path is a directory")
        if "content" not in args:
            raise ValueError("missing content")
        return

    if name == "patch_file":
        # patch_file 故意做得很严格：old_text 必须精确命中且只能出现一次，
        # 这样修改行为才是确定的，失败原因也更容易解释。
        path = context.path(args["path"])
        _reject_protected_write(context, path)
        if not path.is_file():
            raise ValueError("path is not a file")
        old_text = str(args.get("old_text", ""))
        if not old_text:
            raise ValueError("old_text must not be empty")
        if "new_text" not in args:
            raise ValueError("missing new_text")
        text = path.read_text(encoding="utf-8")
        count = text.count(old_text)
        if count != 1:
            raise ValueError(f"old_text must occur exactly once, found {count}")
        return

    if name == "delegate":
        task = str(args.get("task", "")).strip()
        if not task:
            raise ValueError("task must not be empty")
        if context.depth >= context.max_depth:
            raise ValueError("delegate depth exceeded")
        return


def tool_list_files(context, args):
    path = context.path(args.get("path", "."))
    if not path.is_dir():
        raise ValueError("path is not a directory")
    entries = [
        item for item in sorted(path.iterdir(), key=lambda item: (item.is_file(), item.name.lower()))
        if item.name not in IGNORED_PATH_NAMES
    ]
    lines = []
    for entry in entries[:200]:
        kind = "[D]" if entry.is_dir() else "[F]"
        lines.append(f"{kind} {entry.relative_to(context.root)}")
    return "\n".join(lines) or "(empty)"


def tool_read_file(context, args):
    path = context.path(args["path"])
    if not path.is_file():
        raise ValueError("path is not a file")
    start = int(args.get("start", 1))
    end = int(args.get("end", 200))
    if start < 1 or end < start:
        raise ValueError("invalid line range")
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    body = "\n".join(f"{number:>4}: {line}" for number, line in enumerate(lines[start - 1:end], start=start))
    return f"# {path.relative_to(context.root)}\n{body}"


def tool_search(context, args):
    pattern = str(args.get("pattern", "")).strip()
    if not pattern:
        raise ValueError("pattern must not be empty")
    path = context.path(args.get("path", "."))

    if shutil.which("rg"):
        # 优先用 rg，因为搜索会非常频繁，搜索延迟会直接影响 agent 控制循环。
        result = subprocess.run(
            # pattern 来自模型，必须用 -e 传，否则以 - 开头的 pattern 会被 rg 当成选项（比如 --pre 能执行任意程序）。
            ["rg", "-n", "--smart-case", "--max-count", "200", "-e", pattern, "--", str(path)],
            cwd=context.root,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip() or result.stderr.strip() or "(no matches)"

    matches = []
    files = [path] if path.is_file() else [
        item for item in path.rglob("*")
        if item.is_file() and not any(part in IGNORED_PATH_NAMES for part in item.relative_to(context.root).parts)
    ]
    for file_path in files:
        for number, line in enumerate(file_path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
            if pattern.lower() in line.lower():
                matches.append(f"{file_path.relative_to(context.root)}:{number}:{line}")
                if len(matches) >= 200:
                    return "\n".join(matches)
    return "\n".join(matches) or "(no matches)"


def tool_run_shell(context, args):
    command = str(args.get("command", "")).strip()
    if not command:
        raise ValueError("command must not be empty")
    timeout = int(args.get("timeout", 20))
    if timeout < 1 or timeout > 120:
        raise ValueError("timeout must be in [1, 120]")
    try:
        result = shell_lib.run_shell_command(
            command,
            cwd=context.root,
            env=context.shell_env(),
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        return "\n".join([
            f"exit_code: -1",
            "stdout:",
            (exc.stdout or "").strip() or "(empty)",
            "stderr:",
            f"command timed out after {timeout}s",
        ])
    return "\n".join([
        f"exit_code: {result.returncode}",
        "stdout:",
        result.stdout.strip() or "(empty)",
        "stderr:",
        result.stderr.strip() or "(empty)",
    ])


def tool_write_file(context, args):
    path = context.path(args["path"])
    _reject_protected_write(context, path)
    content = str(args["content"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return f"wrote {path.relative_to(context.root)} ({len(content)} chars)"


def tool_patch_file(context, args):
    path = context.path(args["path"])
    _reject_protected_write(context, path)
    if not path.is_file():
        raise ValueError("path is not a file")
    old_text = str(args.get("old_text", ""))
    if not old_text:
        raise ValueError("old_text must not be empty")
    if "new_text" not in args:
        raise ValueError("missing new_text")
    text = path.read_text(encoding="utf-8")
    count = text.count(old_text)
    if count != 1:
        raise ValueError(f"old_text must occur exactly once, found {count}")
    path.write_text(text.replace(old_text, str(args["new_text"]), 1), encoding="utf-8")
    return f"patched {path.relative_to(context.root)}"


def tool_delegate(context, args):
    if context.depth >= context.max_depth:
        raise ValueError("delegate depth exceeded")
    task = str(args.get("task", "")).strip()
    if not task:
        raise ValueError("task must not be empty")
    return context.spawn_delegate(args)


_TOOL_RUNNERS = {
    "list_files": tool_list_files,
    "read_file": tool_read_file,
    "search": tool_search,
    "run_shell": tool_run_shell,
    "write_file": tool_write_file,
    "patch_file": tool_patch_file,
}
