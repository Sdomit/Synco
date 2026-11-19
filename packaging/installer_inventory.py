"""Generate exact Inno uninstall-on-upgrade entries from the cumulative release inventory."""
import argparse
from pathlib import Path, PurePosixPath


def generate(payload, inventory, output, record=False):
    current = {file.relative_to(payload).as_posix() for file in payload.rglob("*") if file.is_file()}
    if not current:
        raise ValueError("Empty installer payload")
    previous = set(inventory.read_text(encoding="utf-8").splitlines())
    for name in current | previous:
        if (not name or name.startswith("/") or ".." in PurePosixPath(name).parts
                or any(c in name for c in '\\:*?"<>|{}')):
            raise ValueError(f"Unexpected installer path {name!r}")
    def directories(files):
        return {str(p) for f in files for p in PurePosixPath(f).parents if p != PurePosixPath(".")}
    removed = sorted(previous - current)
    directories_removed = sorted(directories(previous) - directories(current), key=lambda p: (-p.count("/"), p))
    entries = []
    for kind, paths in (("files", removed), ("dirifempty", directories_removed)):
        for name in paths:
            path = name.replace("/", "\\")
            entries.append(f'Type: {kind}; Name: "{{app}}\\{path}"; Check: Upgrading')
    output.write_text("\n".join(entries) + "\n", encoding="utf-8-sig")
    if record:
        inventory.write_text("\n".join(sorted(current | previous)) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("payload", type=Path)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args()
    generate(args.payload, args.inventory, args.output, args.record)
