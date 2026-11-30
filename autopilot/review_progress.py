#!/usr/bin/env python3
"""保存预审的逐项进度，不运行模型、不作批准、不把检查点当审查通过。

start --project KEY --task ID --material FILE ... --item CHECK ...
record --project KEY --task ID --version HASH --item CHECK --note TEXT [--done] [--agent-id ID]
show --project KEY --task ID [--version HASH]

材料内容和检查项共同决定版本。材料一变，新版的检查项重新待查；旧版发现和子 Agent ID 留着供续查。
所有写入仅在 autopilot/state/scratch/review-progress/，不改协议、批准记录或正式审查输出。
"""

import argparse
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
from pathlib import Path

ROOT = Path(os.environ.get("AUTOPILOT_ROOT") or Path(__file__).resolve().parent.parent)
SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")


def stamp():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def state_path(root: Path, project: str, task: str) -> Path:
    if not SAFE.fullmatch(project) or not SAFE.fullmatch(task):
        raise ValueError("项目和任务编号只能用字母、数字、点、短横线和下划线")
    if not root.is_dir():
        raise ValueError("项目根目录不存在")
    scratch = root.resolve() / "autopilot/state/scratch/review-progress"
    path = scratch / project / f"{task}.json"
    # 不跟随一个把检查点指到 scratch 外的旧符号链接。
    if not path.resolve().is_relative_to(scratch):
        raise ValueError("检查点路径不能离开 scratch/review-progress")
    return path


def materials(paths: list, root: Path) -> list:
    found = {}
    for text in paths:
        path = Path(text)
        path = (path if path.is_absolute() else root / path).resolve()
        if not path.is_file():
            raise ValueError(f"材料不存在或不是文件：{path}")
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        found[str(path)] = {"path": str(path), "sha256": digest.hexdigest()}
    if not found:
        raise ValueError("至少列出一份要审的材料")
    return [found[name] for name in sorted(found)]


def load(path: Path, directory_fd=None) -> dict:
    try:
        fd = os.open(path.name if directory_fd is not None else path, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
    except FileNotFoundError:
        return {"schema": 1, "versions": {}}
    with os.fdopen(fd, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("versions"), dict):
        raise ValueError("检查点格式不符；保留原文件，不能静默覆盖")
    return data


@contextlib.contextmanager
def locked(path: Path):
    """父目录和锁都不跟随 symlink；持锁后用目录 fd 读写，避免路径被切换。"""
    directory_fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    lock_fd = None
    try:
        for part in path.parent.parts[1:]:
            try:
                os.mkdir(part, mode=0o700, dir_fd=directory_fd)
            except FileExistsError:
                pass
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory_fd)
            os.close(directory_fd)
            directory_fd = next_fd
        lock_path = path.with_suffix(".lock")
        lock_fd = os.open(lock_path.name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, mode=0o600, dir_fd=directory_fd)
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        # 在等锁的过程中父目录/目标可能被换过；不把内容写进另一份任务或 scratch 外。
        parent = os.stat(path.parent, follow_symlinks=False)
        opened = os.fstat(directory_fd)
        scratch = path.parent.parent
        if (parent.st_dev, parent.st_ino) != (opened.st_dev, opened.st_ino) or not path.resolve().is_relative_to(scratch):
            raise ValueError("检查点目录在取得锁时被替换")
        try:
            target = os.stat(path.name, dir_fd=directory_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            if stat.S_ISLNK(target.st_mode):
                raise ValueError("检查点不能是符号链接")
        yield directory_fd
    finally:
        if lock_fd is not None:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)
        os.close(directory_fd)


def save(path: Path, data: dict, directory_fd):
    name = None
    try:
        name = f".{path.name}.{secrets.token_hex(12)}"
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode=0o600, dir_fd=directory_fd)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path.name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        os.fsync(directory_fd)
        name = None
    finally:
        if name:
            try:
                os.unlink(name, dir_fd=directory_fd)
            except FileNotFoundError:
                pass


def start(root: Path, project: str, task: str, paths: list, checks: list) -> dict:
    path = state_path(root, project, task)
    checks = list(dict.fromkeys(c.strip() for c in checks if c.strip()))
    if not checks or any(len(c) > 200 for c in checks):
        raise ValueError("至少列出一个检查项，每项不超过 200 字符")
    source = materials(paths, root)
    identity = {"materials": source, "checks": checks}
    version = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    with locked(path) as directory_fd:
        data = load(path, directory_fd)
        data["versions"].setdefault(version, {"materials": source, "items": {c: {"state": "pending", "notes": []} for c in checks},
                                               "agent_ids": [], "created_at": stamp()})
        data.update(current=version, project=project, task=task, updated_at=stamp())
        save(path, data, directory_fd)
    return show(root, project, task, version)


def changed_materials(entry: dict, root: Path) -> list:
    changed = []
    for old in entry["materials"]:
        try:
            current = materials([old["path"]], root)[0]
        except (OSError, ValueError):
            changed.append(old["path"])
        else:
            if current["sha256"] != old["sha256"]:
                changed.append(old["path"])
    return changed


def record(root: Path, project: str, task: str, version: str, item: str, note: str, done=False, agent_id=None, allow_stale=False) -> dict:
    path = state_path(root, project, task)
    if not note.strip() or len(note) > 8000 or (agent_id and len(agent_id) > 256):
        raise ValueError("发现不能为空且不超过 8000 字符；子 Agent ID 不超过 256 字符")
    with locked(path) as directory_fd:
        data = load(path, directory_fd)
        entry = data["versions"].get(version)
        if not entry or item not in entry["items"]:
            raise ValueError("版本或检查项不存在；先用 start 登记材料和检查项")
        changed = changed_materials(entry, root)
        if changed and (done or not allow_stale):
            raise ValueError("材料已变或缺失，不能记为已查；先 start 新版。旧版注释必须显式 --allow-stale，且不能 --done")
        check = entry["items"][item]
        check["state"] = "stale" if changed else "checked" if done else "in_progress"
        check["notes"].append({"text": note.strip(), "at": stamp(), **({"stale_materials": changed} if changed else {})})
        if agent_id and agent_id not in entry["agent_ids"]:
            entry["agent_ids"].append(agent_id)
        entry["updated_at"] = data["updated_at"] = stamp()
        save(path, data, directory_fd)
    return show(root, project, task, version)


def show(root: Path, project: str, task: str, version=None) -> dict:
    data = load(state_path(root, project, task))
    version = version or data.get("current")
    entry = data["versions"].get(version)
    if not entry:
        raise ValueError("没有这份检查点")
    changed = changed_materials(entry, root)
    if changed:
        entry["items"] = {key: {**check, "previous_state": check["state"], "state": "stale"} for key, check in entry["items"].items()}
    return {"project": project, "task": task, "version": version, **entry, "changed_materials": changed,
            "note": "仅为预审进度，不是批准或正式审查通过。材料变更后先 start 新版；旧发现仅作续查线索。"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "record", "show"):
        command = sub.add_parser(name)
        command.add_argument("--project", required=True)
        command.add_argument("--task", required=True)
        if name == "start":
            command.add_argument("--material", action="append", required=True)
            command.add_argument("--item", action="append", required=True)
        else:
            command.add_argument("--version", required=name == "record")
        if name == "record":
            command.add_argument("--item", required=True)
            command.add_argument("--note", required=True)
            command.add_argument("--done", action="store_true")
            command.add_argument("--agent-id")
            command.add_argument("--allow-stale", action="store_true", help="只给旧版本追加过期注释，不能和 --done 一起使用")
    args = parser.parse_args()
    try:
        if args.command == "start":
            result = start(ROOT, args.project, args.task, args.material, args.item)
        elif args.command == "record":
            result = record(ROOT, args.project, args.task, args.version, args.item, args.note, args.done, args.agent_id, args.allow_stale)
        else:
            result = show(ROOT, args.project, args.task, args.version)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, f"检查点没有更新：{exc}\n")
    if args.command == "record":
        # 每次写断点只回短确认；不把此前整份审查意见反复送进模型上下文。
        result = {"project": args.project, "task": args.task, "version": result["version"], "item": args.item,
                  "state": result["items"][args.item]["state"], "changed_materials": result["changed_materials"]}
    else:
        # 完整历史保留在 scratch 的 JSON；续查只需最新发现，避免一次 show 又膨胀上下文。
        result["items"] = {key: {"state": item["state"], "note_count": len(item["notes"]),
                                  "latest_note": item["notes"][-1] if item["notes"] else None}
                           for key, item in result["items"].items()}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
