"""驾驶引擎的端到端测试：沙盒里真跑 engine.py once，claude 是假的（fake_claude.py）。

运行（在项目根目录）：python3 -m unittest discover autopilot/tests -v
每个测试开头写它防的失败方式。
"""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sandbox import BRIEF, Sandbox, source  # noqa: E402


class Base(unittest.TestCase):
    mode, migrated, limits, signed = "auto", True, None, True

    def setUp(self):
        self.box = Sandbox(mode=self.mode, migrated=self.migrated, limits=self.limits, signed=self.signed)
        self.addCleanup(self.box.close)

    def turns(self, kind=None):
        rows = self.box.rows("select * from turns order by id")
        return [r for r in rows if kind is None or r["kind"] == kind]

    def flag(self, call: dict, name: str):
        argv = call["argv"]
        return argv[argv.index(name) + 1]


class SignatureTests(Base):
    signed = False

    def test_unsigned_charter_runs_nothing(self):
        """防：授权书没签，引擎就开始驾驶。"""
        self.box.once()
        self.assertEqual(self.turns(), [])
        project = self.box.project()
        self.assertEqual((project["state"], project["signed"]), ("unsigned", False))
        self.assertIn("没签字", project["charter_problem"])

    def test_signing_starts_takeover_turn(self):
        """防：签了字却没人接手。第一轮的原因是接管对账，用的是 Fable 5.2、high，不开 ultracode。"""
        self.box.sign()
        self.box.once()
        turns = self.turns()
        self.assertEqual([(t["kind"], t["reason"], t["status"]) for t in turns], [("director", "charter.signed", "done")])
        call = self.box.calls()[0]
        self.assertEqual((self.flag(call, "--model"), self.flag(call, "--effort"), self.flag(call, "--permission-mode")),
                         ("claude-fable-5-2", "high", "dontAsk"))
        self.assertNotIn("ultracode", json.dumps(call["argv"]))
        self.assertNotIn("Workflow", call["argv"])
        self.assertEqual(self.flag(call, "--add-dir"), str(self.box.home))
        packet = (self.box.root / "autopilot/state/packets/1.md").read_text(encoding="utf-8")
        self.assertIn("授权书刚签字", packet)

    def test_charter_edited_after_signing_stops_project(self):
        """防：签完字再改授权书（放宽机器、预算）还照旧驾驶。改了就停，通知一次。"""
        self.box.sign()
        self.box.once()
        self.box.charter["hosts"][0]["gpus"] = [0, 1, 2, 3]
        self.box.write_charter()
        self.box.once()
        self.box.once()
        self.assertEqual(len(self.turns()), 1)
        self.assertEqual(self.box.project()["state"], "unsigned")
        self.assertEqual(len([n for n in self.box.notices() if "引擎停下了" in n]), 1)

    def test_sign_needs_terminal(self):
        """防：Agent 替用户签字。没有终端就不签，签字记录不变。"""
        done = self.box.run("charter.py", "sign", "demo")
        self.assertEqual(done.returncode, 2)
        self.assertIn("必须由你本人在终端里运行", done.stdout)
        self.assertFalse((self.box.root / "autopilot/charters/signed.json").exists())

    def test_invalid_charter_is_refused(self):
        """防：写坏的授权书被当成有效的。全自动必须写止损条件；放行规则不能放行批准脚本。"""
        self.box.charter.update(stop_loss=[], allow_extra=["Bash(python3 tools/approve_protocol.py *)"])
        self.box.write_charter()
        self.box.sign()
        done = self.box.run("charter.py", "check")
        self.assertEqual(done.returncode, 1)
        self.assertIn("stop_loss", done.stdout)
        self.box.once()
        self.assertEqual(self.turns(), [])


class NotMigratedTests(Base):
    migrated = False

    def test_no_migration_no_driving(self):
        """防：冻结 hook 还没护住签字记录（迁移没做）时，写一条签字记录就能让引擎开跑。"""
        self.box.once()
        self.assertEqual(self.turns(), [])
        self.assertIn("迁移还没做", self.box.project()["charter_problem"])


class ReceiptTests(Base):
    def test_receipt_drives_everything(self):
        """防：一轮做完，结果只进了通知、没人接。回执里的决定、红线问题、下一次叫醒都要落到库里和看板上。"""
        self.box.plan(director=[{"receipt": {
            "status": "progress", "station": "protocol", "summary": "读完文档，起草了协议",
            "next": {"wake_after_min": 90, "reason": "等审查"},
            "decisions": [{"text": "补跑 3 个 OOM 的运行", "why": "环境原因", "undo": "halt 后不计入"}],
            "ask_user": [{"red_line": "submit", "question": "投主会还是 Findings？", "options": ["主会", "Findings"],
                          "recommend": "主会", "why": "数据够", "blocking": False}],
            "denied": ["ssh other-host ls"]}}])
        self.box.once()
        project = self.box.project()
        self.assertEqual((project["state"], project["station"]), ("scheduled", "protocol"))
        self.assertEqual(project["decisions"][0]["text"], "补跑 3 个 OOM 的运行")
        self.assertEqual(project["asks"][0]["options"], ["主会", "Findings"])
        self.assertEqual(self.box.board()["asks_open"], 1)
        self.assertIn("等审查", json.dumps(self.box.rows("select * from wakes where status = 'pending'"), ensure_ascii=False))
        notices = [n for n in self.box.notices() if "要你定" in n]
        self.assertEqual(len(notices), 1)
        self.assertIn("投主会还是 Findings", notices[0])

    def test_answer_wakes_director_with_the_answer(self):
        """防：用户答了红线问题，答案只进了文档、回不到提问的主管。"""
        self.box.plan(director=[{"receipt": {"status": "waiting", "summary": "等你定投哪",
                                             "ask_user": [{"red_line": "submit", "question": "投哪？", "options": ["主会", "Findings"], "blocking": True}]}}])
        self.box.once()
        self.assertEqual(self.box.project()["state"], "waiting_user")
        ask = self.box.project()["asks"][0]["id"]
        self.box.drop({"kind": "answer", "project": "demo", "ask": ask, "option": "主会", "note": "冲一下"})
        self.box.once()
        turns = self.turns("director")
        self.assertEqual(turns[-1]["reason"], "user.answer")
        packet = (self.box.root / f"autopilot/state/packets/{turns[-1]['id']}.md").read_text(encoding="utf-8")
        self.assertIn("主会", packet)
        self.assertIn("冲一下", packet)
        self.assertEqual(self.box.rows("select status, answer from asks")[0], {"status": "answered", "answer": "主会"})
        self.assertEqual(self.box.project()["asks"], [])

    def test_veto_reaches_director(self):
        """防：用户否决了一条 AI 自定的决定，却没人去撤回。"""
        self.box.plan(director=[{"receipt": {"status": "progress", "summary": "x", "decisions": [{"text": "换了指标", "why": "y", "undo": "换回去"}]}}])
        self.box.once()
        decision = self.box.project()["decisions"][0]["id"]
        self.box.drop({"kind": "veto", "project": "demo", "decision": decision, "note": "不许换指标"})
        self.box.once()
        self.assertEqual(self.turns("director")[-1]["reason"], "user.veto")
        self.assertTrue(self.box.project()["decisions"][0]["vetoed"])
        packet = (self.box.root / f"autopilot/state/packets/{self.turns('director')[-1]['id']}.md").read_text(encoding="utf-8")
        self.assertIn("不许换指标", packet)

    def test_missing_receipt_is_asked_for(self):
        """防：主管干完没交回执，引擎不知道做了什么，项目悬在那。续上同一段会话只要回执。"""
        self.box.plan(director=[{"mode": "no_receipt"}], receipt=[{"receipt": {"status": "progress", "station": "lit", "summary": "补上了"}}])
        self.box.once()
        kinds = [(t["kind"], t["status"]) for t in self.turns()]
        self.assertEqual(kinds, [("director", "done"), ("receipt", "done")])
        self.assertEqual(self.flag(self.box.calls()[1], "--resume"), "sess-1")
        first = self.turns()[0]
        self.assertEqual(json.loads(first["receipt"])["summary"], "补上了")
        self.assertEqual(self.box.project()["station"], "lit")

    def test_no_next_wake_still_gets_heartbeat(self):
        """防：主管没排下一次叫醒，项目悄悄停下。兜底排一次巡视。"""
        self.box.plan(director=[{"receipt": {"status": "progress", "summary": "没排下一步"}}])
        self.box.once()
        wakes = self.box.rows("select reason from wakes where status = 'pending'")
        self.assertEqual([w["reason"] for w in wakes], ["heartbeat"])
        self.assertIsNotNone(self.box.project()["next_wake"])

    def test_done_project_is_left_alone(self):
        """防：做完的项目还被反复叫醒烧额度。"""
        self.box.plan(director=[{"receipt": {"status": "done", "summary": "投稿包交给用户了"}}])
        self.box.once()
        self.box.once()
        self.assertEqual(len(self.turns()), 1)
        self.assertEqual(self.box.project()["state"], "done")
        self.assertEqual(self.box.rows("select * from wakes where status = 'pending'"), [])


class InterruptionTests(Base):
    limits = {"turn_timeout_min": 0.03, "max_retries": 1}

    def test_quota_limit_holds_then_resumes_same_session(self):
        """防：撞到会话额度就断在那，要人手动重发（原来中台的做法）。到点续上同一段会话，不通知。"""
        # 整个会话的额度用完（所有模型共用）：配了备用模型的话，备用的也一样撞
        self.box.plan(limited_models=self.box.models(), limit_style="session")
        self.box.once()
        held = self.turns()
        self.assertEqual({t["status"] for t in held}, {"held"})
        self.assertEqual(self.box.project()["state"], "held")
        self.assertIsNotNone(self.box.board()["engine"]["hold_until"])
        self.assertEqual([n for n in self.box.notices() if "没跑成" in n], [])
        self.box.once()  # 额度没恢复：什么都不起
        self.assertEqual(len(self.turns()), len(held))
        self.box.plan()
        self.box.due_now()
        self.box.once()
        last = self.turns()[-1]
        call = self.box.calls()[-1]
        if "叫醒原样退回" in source("autopilot/engine.py"):
            # 11-11 的修复：一开始就被拒、一点活没干的轮次，叫醒原样退回；恢复后重新开一轮，原来的原因照样带着
            self.assertEqual(last["status"], "done")
            self.assertIn("charter.signed", last["reason"])
            self.assertNotIn("--resume", call["argv"])
        else:  # 旧版：续上同一段会话
            self.assertEqual((last["reason"], last["status"]), ("resume", "done"))
            self.assertEqual((call["kind"], self.flag(call, "--resume")), ("resume", "sess-1"))

    def test_timeout_retries_then_reports_once(self):
        """防：超时的一轮没人管，或者无限重试烧钱。重试用完通知一次，之后拉长间隔再试。"""
        self.box.plan(director=[{"mode": "hang"}], resume=[{"mode": "hang"}, {"mode": "hang"}])
        self.box.once()
        self.assertEqual([t["status"] for t in self.turns()], ["failed", "failed"])  # 第一次加一次重试
        self.assertEqual(self.box.project()["state"], "failing")
        self.assertEqual(len([n for n in self.box.notices() if "连续几轮没跑成" in n]), 1)
        self.assertEqual([w["reason"] for w in self.box.rows("select reason from wakes where status = 'pending'")], ["heartbeat"])

    def test_crash_without_output_is_retried(self):
        """防：claude 没输出就退出时，车道一直占着。"""
        self.box.plan(director=[{"mode": "crash"}])
        self.box.once()
        turns = self.turns()
        self.assertEqual((turns[0]["status"], turns[1]["status"]), ("failed", "done"))
        self.assertEqual(self.box.project()["state"], "scheduled")

    def test_stop_file_pauses_everything(self):
        """防：急停文件放上了还在起新的一轮。"""
        (self.box.root / "autopilot" / "STOP").write_text("", encoding="utf-8")
        self.box.once()
        self.assertEqual(self.turns(), [])
        self.assertEqual(self.box.project()["state"], "paused")

    def test_restart_marks_running_turn_interrupted(self):
        """防：引擎重启后，上次没跑完的轮次永远停在"运行中"。标成被打断，排一次续上。"""
        self.box.once()
        self.box.execute("insert into turns (project, kind, reason, status, started_at) values ('demo', 'director', 'timer', 'running', '2026-01-01T00:00:00')")
        self.box.once()
        rows = self.turns()
        self.assertEqual(rows[1]["status"], "interrupted")
        self.assertEqual(rows[2]["reason"].split(" + ")[0], "resume")


class GateTests(Base):
    def request(self, **gate):
        self.box.plan(director=[{"receipt": {"status": "waiting", "station": "protocol", "summary": "协议写好了，送审", "gates": [gate]}}],
                      review=self.reviews)

    reviews = [{"verdict": {"verdict": "pass", "summary": "可以冻结", "issues": []}}]

    def manifest(self):
        path = self.box.root / "experiments" / "approved_protocols.json"
        return json.loads(path.read_text(encoding="utf-8"))["protocols"] if path.is_file() else []

    def test_delegate_approves_protocol_and_wakes_director(self):
        """防：协议写好了卡在等人批。全自动：检查过、独立审查通过就登记，并照实标成代批。"""
        self.box.protocol()
        self.request(kind="protocol", id="demo-proto")
        self.box.once()
        entry = self.manifest()[0]
        self.assertEqual(entry["approved_by"], "delegate:auto:demo")
        self.assertIn("不是用户本人批准", entry["note"])
        self.assertEqual(entry["delegate"]["verdicts"][0]["reviewer"], "protocol-reviewer")
        gate = self.box.rows("select * from gates")[0]
        self.assertEqual((gate["status"], gate["policy"]), ("passed", "delegate"))
        kinds = [(t["kind"], t["reason"].split(":")[0]) for t in self.turns()]
        self.assertEqual(kinds, [("director", "charter.signed"), ("review", "gate"), ("director", "gate.passed")])
        review = [c for c in self.box.calls() if c["kind"] == "review"][0]
        allowed = review["argv"][review["argv"].index("--allowedTools") + 1:review["argv"].index("--disallowedTools")]
        self.assertEqual(allowed, ["Read", "Grep", "Glob"])  # 审查只读

    def test_failed_review_blocks_and_returns_issues(self):
        """防：审查没过也登记了；或者没过之后意见回不到主管手里。"""
        self.reviews = [{"verdict": {"verdict": "fail", "summary": "预期没写幅度",
                                     "issues": [{"severity": "major", "where": "main", "what": "expected 只写了更好", "fix": "写幅度"}]}}]
        self.box.protocol()
        self.request(kind="protocol", id="demo-proto")
        self.box.once()
        self.assertEqual(self.manifest(), [])
        self.assertEqual(self.box.rows("select status from gates")[0]["status"], "failed")
        last = self.turns("director")[-1]
        self.assertEqual(last["reason"], "gate.failed")
        packet = (self.box.root / f"autopilot/state/packets/{last['id']}.md").read_text(encoding="utf-8")
        self.assertIn("expected 只写了更好", packet)

    def test_pass_verdict_with_major_issue_counts_as_fail(self):
        """防：审查嘴上说通过、却列了严重问题，照样登记。"""
        self.reviews = [{"verdict": {"verdict": "pass", "summary": "基本可以", "issues": [{"severity": "blocker", "where": "x", "what": "y", "fix": "z"}]}}]
        self.box.protocol()
        self.request(kind="protocol", id="demo-proto")
        self.box.once()
        self.assertEqual(self.manifest(), [])

    def test_protocol_beyond_charter_is_refused_before_review(self):
        """防：协议用了授权书没给的机器或卡，也被代批了。确定性检查先拦，不花审查的钱。"""
        self.box.protocol(host={"alias": "gpu9", "device": "cuda", "gpus": [0], "gpu_mem_gb": 10, "max_parallel": 1, "yield_to": []})
        self.request(kind="protocol", id="demo-proto")
        self.box.once()
        self.assertEqual(self.manifest(), [])
        self.assertEqual(self.turns("review"), [])
        detail = json.loads(self.box.rows("select detail from gates")[0]["detail"])
        self.assertIn("不在授权书里", "".join(detail["problems"]))

    def test_unfair_baseline_budget_is_refused(self):
        """防：基线调参预算少于本方法的协议被代批（批准脚本本来会拦）。"""
        self.box.protocol(baseline_budget=0)
        self.request(kind="protocol", id="demo-proto")
        self.box.once()
        self.assertEqual(self.manifest(), [])
        self.assertIn("调参预算", self.box.rows("select detail from gates")[0]["detail"])

    def test_protocol_changed_after_review_is_refused(self):
        """防：审查看的是一版，登记的是另一版。"""
        path = self.box.protocol()
        self.request(kind="protocol", id="demo-proto")
        self.box.set_limit("turns_per_day_total", 1)  # 今天的轮次只够主管那一轮：检查过了，审查还起不来
        self.box.once()
        self.assertEqual(self.box.rows("select status from gates")[0]["status"], "reviewing")
        spec = json.loads(path.read_text(encoding="utf-8"))
        spec["experiments"][0]["expected"] = "比最强基线高 5 到 9 个点"
        path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        self.box.set_limit("turns_per_day_total", 30)
        self.box.once()  # 审查看到的已经是改过的那一版，检查时记下的是原来那一版
        self.assertEqual(self.manifest(), [])
        self.assertIn("审查之后被改过", self.box.rows("select detail from gates")[0]["detail"])

    def test_runner_is_built_from_template_within_charter(self):
        """防：runner 要用户复制、点按钮才有。配置过校验、不出授权书就自动建；出了授权书的拒绝。"""
        self.box.protocol()
        self.request(kind="protocol", id="demo-proto")
        self.box.once()
        config = {"protocol": "demo-proto", "driver": "hub", "active": True, "host": "gpu1", "remote_root": "/data/me/demo/hub/demo-proto",
                  "python": "/usr/bin/python3", "entry": "run_one.py", "ledger": "runs-gpu1.jsonl", "outputs": ["episodes"], "lease_hours": 12,
                  "yield_to": ["train_x"], "stop_files": [], "env": {}, "wrapper": []}
        self.box.put("experiments/demo-proto/runner.proposed.json", json.dumps(config))
        self.box.plan(director=[{"receipt": {"status": "waiting", "summary": "建 runner", "gates": [{"kind": "runner", "id": "demo-proto"}]}}])
        self.box.due_now()
        self.box.once()
        gate = self.box.rows("select * from gates where kind = 'runner'")[0]
        self.assertEqual(gate["status"], "passed", gate["detail"])
        runner = self.box.root / "experiments/demo-proto/runner"
        self.assertEqual(sorted(p.name for p in runner.iterdir()), ["remote.sh", "runner.json", "worker.py"])
        self.assertEqual((runner / "worker.py").read_bytes(), (self.box.root / "hub/patches/runner-template/worker.py").read_bytes())
        config["remote_root"] = "/home/someone-else/hub/demo-proto"
        self.box.put("experiments/demo-proto/runner.proposed.json", json.dumps(config))
        self.box.plan(director=[{"receipt": {"status": "waiting", "summary": "改 runner", "gates": [{"kind": "runner", "id": "demo-proto"}]}}])
        self.box.execute("delete from gates where kind = 'runner'")
        self.box.due_now()
        self.box.once()
        self.assertIn("工作目录", self.box.rows("select detail from gates where kind = 'runner'")[0]["detail"])

    def test_delegate_refuses_callers_other_than_engine(self):
        """防：Agent 自己导入 delegate.py 登记批准。只认引擎进程。"""
        self.box.protocol()
        code = ("import sys; sys.path.insert(0, 'autopilot'); import delegate\n"
                "try:\n    delegate.approve_protocol('demo', 'demo-proto', 'x', [])\nexcept delegate.Refused as exc:\n    print('REFUSED', exc.args[0])\n")
        script = self.box.put("fake/call_delegate.py", code)
        import subprocess
        done = subprocess.run([sys.executable, str(script)], cwd=self.box.root, env=self.box.env(), capture_output=True, text=True)
        self.assertIn("REFUSED", done.stdout)
        self.assertIn("只能由引擎调用", done.stdout)
        self.assertEqual(self.manifest(), [])


class SemiTests(Base):
    mode = "semi"

    def test_semi_statement_waits_for_user_but_protocol_is_delegated(self):
        """防：半自动里 Lean 陈述被代批（用户选的是陈述由他本人批）；协议仍然代批，不来打扰他。"""
        packet = ("# 审批包\n\n```bash\npython3 tools/approve_statement.py --id demo-bound \\\n"
                  "  --statement lean/AutoResearch/Statements/Demo.lean \\\n  --proof-module AutoResearch.Proofs.Demo \\\n"
                  "  --obligation AutoResearch.Demo.Claim=AutoResearch.Demo.claim\n```\n")
        self.box.put("research/demo/formal/Demo-approval.md", packet)
        self.box.protocol()
        self.box.plan(director=[{"receipt": {"status": "waiting", "summary": "陈述和协议都写好了",
                                             "gates": [{"kind": "statement", "packet": "research/demo/formal/Demo-approval.md"},
                                                       {"kind": "protocol", "id": "demo-proto"}]}}])
        self.box.once()
        gates = {g["kind"]: g for g in self.box.rows("select * from gates")}
        self.assertEqual((gates["statement"]["status"], gates["statement"]["subject"]), ("waiting_user", "demo-bound"))
        self.assertEqual(gates["protocol"]["status"], "passed")
        self.assertFalse((self.box.root / "lean" / "approved.json").exists())
        self.assertEqual(len([n for n in self.box.notices() if "要你批" in n and "demo-bound" in n]), 1)
        self.assertEqual(self.box.project()["state"], "waiting_user")
        self.assertEqual([t["reason"].split(":")[0] for t in self.turns("review")], ["gate"])  # 只有协议那一份审查


class EventTests(Base):
    def test_runs_done_fetches_audits_and_wakes(self):
        """防：实验跑完没人知道、审计过了没人接。中台发 runs.done，引擎先跑审计再叫醒主管。"""
        self.box.protocol()
        self.box.once()  # 第一拍只记下中台事件的位置，不翻旧账
        self.box.hub_event("portfolio", "runs.done", "demo-proto", "盯进度发现全部跑完")
        self.box.hub_event("portfolio", "runs.done", "someone-elses-proto")
        self.box.once()
        last = self.turns("director")[-1]
        self.assertEqual(last["reason"], "runs.done:demo-proto")
        packet = (self.box.root / f"autopilot/state/packets/{last['id']}.md").read_text(encoding="utf-8")
        self.assertIn("引擎已经替你做了：demo-proto 的拉账本和审计", packet)
        self.assertIn("audit", packet)
        self.assertEqual(len(self.turns("director")), 2)  # 别人的协议不叫醒这个项目

    def test_run_trouble_wakes_director(self):
        """防：有运行失败、worker 全退了只推通知（原来 114/117 卡了 7.5 小时）。叫醒主管去诊断。"""
        self.box.protocol()
        self.box.once()
        self.box.put("hub/state/watch/demo-proto.json", json.dumps({
            "checked_at": "2026-01-01T10:00:00", "told": {"failed": 3, "stalled": True},
            "status": {"progress": {"done": 114, "total": 117, "failed": 3}}}))
        self.box.once()
        last = self.turns("director")[-1]
        self.assertEqual(last["reason"], "runs.trouble:demo-proto")
        packet = (self.box.root / f"autopilot/state/packets/{last['id']}.md").read_text(encoding="utf-8")
        self.assertIn("没有活的 worker", packet)
        self.box.once()  # 状态没变：不重复叫醒
        self.assertEqual(self.turns("director")[-1]["id"], last["id"])

    def test_daily_cap_defers_without_noise(self):
        """防：一个项目把一天的额度烧光，或者超了上限就推一堆通知。排到明天，不通知。"""
        self.box.charter["budget"]["turns_per_day"] = 1
        self.box.write_charter()
        self.box.sign()
        self.box.plan(director=[{"receipt": {"status": "progress", "summary": "x", "next": {"wake_after_min": 1}}}])
        self.box.once()
        self.box.due_now()
        self.box.once()
        self.assertEqual(len(self.turns()), 1)
        self.assertEqual(self.box.notices(), [])
        self.box.drop({"kind": "say", "project": "demo", "text": "先做消融"})  # 用户的话不受上限限制
        self.box.once()
        self.assertEqual(len(self.turns()), 2)
        self.assertIn("user.say", self.turns()[-1]["reason"])


class ToolTests(Base):
    def test_user_only_commands_need_terminal(self):
        """防：Agent 替用户回答红线问题、否决决定。"""
        for args in (("answer", "1", "主会"), ("veto", "1", "不行"), ("say", "demo", "你好")):
            done = self.box.run("engine.py", *args)
            self.assertEqual(done.returncode, 2, args)
        self.assertEqual(list((self.box.root / "autopilot" / "state" / "inbox").glob("*.json")) if (self.box.root / "autopilot" / "state" / "inbox").is_dir() else [], [])

    def test_director_cannot_be_given_dangerous_tools(self):
        """防：权限档松了。主管的禁止名单里要有批准脚本、签字、代批、回答红线、读密钥；放行里要有授权书的机器和项目的家。"""
        self.box.once()
        argv = self.box.calls()[0]["argv"]
        allowed = argv[argv.index("--allowedTools") + 1:argv.index("--disallowedTools")]
        denied = argv[argv.index("--disallowedTools") + 1:]
        for rule in ("Bash(*approve_statement*)", "Bash(*approve_protocol*)", "Bash(*hub.py*decide*)", "Bash(*charter.py*sign*)",
                     "Bash(*delegate.py*)", "Bash(*engine.py*answer*)", "Bash(git push*)", "Edit(autopilot/state/inbox/**)",
                     "Edit(autopilot/charters/**)", "Read(~/.ssh/**)"):
            self.assertIn(rule, denied)
        self.assertIn("Bash(ssh gpu1 *)", allowed)
        self.assertIn(f"Edit(/{self.box.home}/**)", allowed)
        self.assertIn("Bash(bash scripts/train.sh *)", allowed)  # 授权书 allow_extra
        self.assertIn("WebFetch(domain:arxiv.org)", allowed)     # 和中台同一份网站白名单
        self.assertFalse([rule for rule in allowed if rule in ("Bash", "Bash(*)", "Edit", "Write")])

    def test_doctor_reports_dead_engine(self):
        """防：引擎挂了没人知道。有签过字的项目、心跳却没有时，doctor 返回 1（中台夜检据此通知）。"""
        done = self.box.run("engine.py", "doctor", "--quiet")
        self.assertEqual(done.returncode, 1)
        self.assertIn("引擎没在跑", done.stdout)
        self.box.once()
        done = self.box.run("engine.py", "doctor", "--quiet")
        self.assertEqual((done.returncode, done.stdout.strip()), (0, ""))

    def test_status_reads_like_a_person_wrote_it(self):
        self.box.plan(director=[{"receipt": {"status": "waiting", "summary": "等你定",
                                             "ask_user": [{"red_line": "submit", "question": "投哪？", "options": ["主会", "Findings"], "recommend": "主会"}]}}])
        self.box.once()
        out = self.box.run("engine.py", "status").stdout
        self.assertIn("[全自动] 示例项目（demo）", out)
        self.assertIn("等你定 #1：投哪？", out)


if __name__ == "__main__":
    unittest.main()
