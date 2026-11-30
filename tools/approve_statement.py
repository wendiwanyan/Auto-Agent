#!/usr/bin/env python3
"""批准一个 Lean 陈述。

记录陈述文件及其依赖的项目模块的哈希、要证明的命题和对应定理、当前的工具链和 Mathlib 版本。
批准后这些文件即被冻结：之后的任何改动都会让 tools/lean_gate.py 报失败。

只能由用户本人在终端里运行，Agent 不能运行。

用法（在项目根目录）：
  python3 tools/approve_statement.py \\
    --id demo-gd-contracts \\
    --statement lean/AutoResearch/Statements/Demo.lean \\
    --proof-module AutoResearch.Proofs.Demo \\
    --obligation AutoResearch.Demo.GdContracts=AutoResearch.Demo.gdContracts \\
    --obligation AutoResearch.Demo.GdContracts.Satisfiable=AutoResearch.Demo.gdContracts_satisfiable
"""

import argparse
import datetime
import getpass
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lean_gate import LEAN_DIR, MANIFEST, ROOT, current_versions, module_name, module_path, project_closure, sha256


def main() -> int:
    parser = argparse.ArgumentParser(description="批准一个 Lean 陈述（只能由用户本人运行）")
    parser.add_argument("--id", required=True, help="批准记录的编号，例如 demo-gd-contracts")
    parser.add_argument("--statement", required=True, help="陈述文件，例如 lean/AutoResearch/Statements/Demo.lean")
    parser.add_argument("--proof-module", required=True, help="证明模块，例如 AutoResearch.Proofs.Demo")
    parser.add_argument("--obligation", action="append", required=True, metavar="命题=定理",
                        help="要证明的命题和对应的定理名，可以写多次")
    parser.add_argument("--by", default=getpass.getuser(), help="批准人，默认是当前系统用户")
    parser.add_argument("--note", default="", help="备注")
    parser.add_argument("--yes", action="store_true", help="不再询问 y/N，直接批准（仍然必须由你本人在终端里运行）")
    args = parser.parse_args()

    statement = Path(args.statement).resolve()
    statements_dir = LEAN_DIR / "AutoResearch" / "Statements"
    if not statement.is_file() or statements_dir not in statement.parents:
        print(f"陈述文件必须放在 {statements_dir.relative_to(ROOT)} 下：{args.statement}")
        return 2

    obligations = []
    for item in args.obligation:
        prop, sep, proof = item.partition("=")
        if not sep or not prop.strip() or not proof.strip():
            print(f"--obligation 的格式应为 命题=定理：{item}")
            return 2
        obligations.append({"prop": prop.strip(), "proof": proof.strip()})

    closure = project_closure([module_name(statement)])
    outside = sorted(m for m in closure if not m.startswith("AutoResearch.Statements."))
    if outside:
        print(f"陈述只能依赖 Mathlib 和其他陈述模块，但它导入了：{'、'.join(outside)}")
        return 2
    frozen_files = {}
    for module in sorted(closure):
        path = module_path(module)
        if not path.is_file():
            print(f"找不到模块 {module} 对应的文件 {path}")
            return 2
        frozen_files[str(path.relative_to(LEAN_DIR))] = sha256(path)

    toolchain, mathlib_rev = current_versions()
    print(statement.read_text(encoding="utf-8"))
    print("-" * 60)
    print(f"冻结文件：{'、'.join(frozen_files)}")
    print(f"证明模块：{args.proof_module}")
    for o in obligations:
        print(f"要证明：{o['prop']}，由定理 {o['proof']} 给出")
    print(f"工具链：{toolchain}　Mathlib：{mathlib_rev}")
    if not sys.stdin.isatty():  # 和 approve_protocol.py 一样：没有终端就不批准，--yes 也不例外
        print("批准必须由你本人在终端里运行。")
        return 2
    if not args.yes and input("确认批准？批准后以上文件将被冻结 [y/N] ").strip().lower() != "y":
        print("已取消。")
        return 1

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.is_file() else {"statements": []}
    entry = {
        "id": args.id,
        "statement": str(statement.relative_to(LEAN_DIR)),
        "proof_module": args.proof_module,
        "obligations": obligations,
        "frozen_files": frozen_files,
        "toolchain": toolchain,
        "mathlib_rev": mathlib_rev,
        "approved_by": args.by,
        "approved_at": datetime.date.today().isoformat(),
        "note": args.note,
    }
    manifest["statements"] = [e for e in manifest["statements"] if e["id"] != args.id] + [entry]
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已批准 {args.id}，记录在 {MANIFEST.relative_to(ROOT)}。可以运行 python3 tools/lean_gate.py 检查证明。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
