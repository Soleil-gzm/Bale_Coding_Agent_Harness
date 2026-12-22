def split_ext(name):
    """Split "archive.tar.gz" into ("archive", ".tar.gz"); "README" -> ("README", "")."""
    stem, _, ext = name.partition(".")
    return stem, "." + ext


def output_name(source, suffix):
    stem, ext = split_ext(source)
    return f"{stem}{suffix}{ext}"
