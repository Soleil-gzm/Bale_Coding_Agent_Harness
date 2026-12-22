def run(paths, out):
    total = 0
    for path in paths:
        with open(path, encoding="utf-8") as handle:
            count = sum(1 for _ in handle)
        total += count
    out.write(f"total {total}\n")
    return total
