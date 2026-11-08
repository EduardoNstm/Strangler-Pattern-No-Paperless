"""Opt-in local runner configuration; never print its credentials.

Run inside a disposable Python container mounting gitlab-runner-config at
/config. Without --apply, validate the change but leave config.toml untouched.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shutil
import tempfile
import tomllib
from datetime import UTC, datetime
from pathlib import Path


def set_field(block: str, section: str, key: str, value: object) -> str:
    header = "[[runners]]" if not section else f"[runners.{section}]"
    headers = list(re.finditer(r"(?m)^\s*\[.+?\]\s*$", block))
    match = next((item for item in headers if item.group().strip() == header), None)
    if match is None:
        return block.rstrip() + f"\n\n{header}\n  {key} = {json.dumps(value)}\n"
    end = next((item.start() for item in headers if item.start() > match.start()), len(block))
    body = block[match.end():end]
    # Existing values used here are scalar or single-line arrays. Refuse a
    # multiline value rather than editing part of a potentially sensitive file.
    pattern = rf"(?m)^([ \t]*){re.escape(key)}[ \t]*=[ \t]*(.*)$"
    found = re.search(pattern, body)
    line = f"  {key} = {json.dumps(value)}"
    if found:
        old = found.group(2).split("#", 1)[0].strip()
        if old.startswith("[") and not old.endswith("]"):
            raise ValueError("Multiline field needs manual review; configuration unchanged")
        body = body[:found.start()] + line + body[found.end():]
    else:
        body = "\n" + line + "\n" + body.lstrip("\n")
    return block[:match.end()] + body + block[end:]


def prepare(text: str, name: str) -> str:
    before = tomllib.loads(text)
    candidates = [(i, r) for i, r in enumerate(before.get("runners", []))
                  if r.get("name") == name and r.get("executor") == "docker"]
    if len(candidates) != 1:
        raise ValueError("Expected exactly one matching Docker runner; configuration unchanged")
    index, runner = candidates[0]
    docker = runner.get("docker", {})
    if docker.get("privileged", False):
        raise ValueError("Expected privileged=false; configuration unchanged")
    volumes = list(docker.get("volumes", []))
    for required in ("/var/run/docker.sock:/var/run/docker.sock", "/builds:/builds"):
        target = required.split(":")[1]
        for current in volumes:
            parts = current.split(":")
            destination = parts[1] if len(parts) > 1 else parts[0]
            if destination == target and current != required:
                raise ValueError("Conflicting Docker mount needs manual review; configuration unchanged")
        if required not in volumes:
            volumes.append(required)
    expected = copy.deepcopy(before)
    desired = expected["runners"][index]
    desired["builds_dir"] = "/builds"
    desired.setdefault("custom_build_dir", {})["enabled"] = True
    desired["docker"]["volumes"] = volumes
    positions = list(re.finditer(r"(?m)^\[\[runners\]\][ \t]*$", text))
    start = positions[index].start()
    end = positions[index + 1].start() if index + 1 < len(positions) else len(text)
    block = text[start:end]
    block = set_field(block, "", "builds_dir", "/builds")
    block = set_field(block, "docker", "volumes", volumes)
    block = set_field(block, "custom_build_dir", "enabled", True)
    result = text[:start] + block + text[end:]
    if tomllib.loads(result) != expected:
        raise ValueError("Configuration preservation check failed; original unchanged")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--name", default="docker-runner")
    args = parser.parse_args()
    path = Path("/config/config.toml")
    try:
        original = path.read_text(encoding="utf-8")
        updated = prepare(original, args.name)
        if updated == original:
            print("Runner already configured; no changes")
            return 0
        if not args.apply:
            print("Validated: socket sharing, /builds sharing and custom clone directories; no changes applied")
            return 0
        backup = path.with_name("config.toml.backup-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ"))
        shutil.copy2(path, backup)
        stat = path.stat()
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                             prefix=".config-", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(updated)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, stat.st_mode & 0o777)
            os.chown(temporary, stat.st_uid, stat.st_gid)
            os.replace(temporary, path)
            temporary = None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        print(f"Runner configured; backup retained at /config/{backup.name}; credentials preserved")
        return 0
    except (OSError, ValueError, KeyError, IndexError):
        print("Runner configuration failed; credentials omitted. Check runner name, mounts and file format.")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
