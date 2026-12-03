#!/usr/bin/env python3
"""One driver for an OMX real-to-sim / sim-to-real loop iteration. It only calls the existing tools as subprocess CLIs; it never
moves an arm, never opens ssh to a cell host (the real attempt stays a person-supervised step, D-911, from landed main, D-932).

  omx_loop.py STAGE --run-dir RUN [--preset P] [--run]          default: print the commands (plan), write nothing
stages, in loop order (each writes RUN/<n>-<stage>/manifest.json with inputs+digests, commands, outputs, code sha):
  r2s     --capture DIR [--prev SNAP] [--twin D] [--dr-next F]   copy the capture, measure, diff against --prev
  rank    --sweep DIR [--run-sweep] [--snapshot SNAP]            (sim), (sweep run), rank; same --preset/--choice everywhere
  offer   --sweep DIR --store FILE                               offers --merge into a local review copy
  ingest  --sweep DIR --attempts F --cell C [--episodes ROOT]    attempt-episode join, then ingest (tier-proof verdicts)
  gate    --sweep DIR --fit F --candidate N --base-stack F --stack F --grasp F   omx_sysid task --real real_outcomes.jsonl (needs physics-tagged rows)
  twin    --cell C [--twin-host ai|model] [--local-twin]       omx_twin replay + report on a remote_sim host (episodes ship on a WIP commit); --cell is a path on that host
  feedback --attempts F [--twin D]                               aggregate real attempts + optional twin outputs into feedback_report.json and dr_next.json
  all     r2s -> rank -> offer, and with --attempts also ingest -> gate (only with --fit) -> twin -> r2s again (twin + dr_next fed in)
Shortcuts: `omx_twin batch` reads episodes over ssh from the site PC, so the twin stage replays the joined local episodes instead;
`capture` (ssh to the site PC) is not a stage, pass an existing capture folder. The owner's choices.json is reserved for site use.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from omx_real2sim_stage import stage_files  # noqa: E402

sys.path.insert(0, str(ROOT / "tools/remote"))
import host_caps  # noqa: E402

_REAL_STAGE_FILES = stage_files
PRESET = "v24-20261114-cad194"  # physical cell: switch to cad190 only after the v25 docks are printed and the plates are moved (DL-52)
R2S, SWEEP, TWIN = "tools/sim/omx_real2sim.py", "tools/sim/omx_carry_sweep.py", "tools/sim/omx_twin.py"
SYSID = "tools/sim/omx_sysid.py"
FEEDBACK = "tools/sim/omx_real_feedback.py"
PROMOTE = "tools/sim/omx_policy_promotion.py"
JOIN = "deploy/robot/omx/cell_attempt_episodes.py"
REMOTE_SIM, TWIN_HOSTS, EP_PREFIX = "tools/remote/remote_sim.py", ("ai", "model"), "deploy/robot/omx/sim/twin_episodes/"
ALLOWED = {REMOTE_SIM: {"--host", "--needs"}, R2S: {"measure", "diff", "sim"}, SWEEP: {"run", "rank", "offers", "ingest"}, TWIN: {"replay", "report"}, SYSID: {"task"}, FEEDBACK: None, PROMOTE: None, JOIN: None}


class Refused(SystemExit):
    pass


def guard(argv) -> None:
    """Every command is one of the allowed tool CLIs with an allowed subcommand: no ssh/scp, no arm, no capture/batch/live."""
    tokens = [str(t) for t in argv]
    if any(Path(t).name.lower().removesuffix(".exe") in ("ssh", "scp", "sftp", "adb") for t in tokens):
        raise Refused(f"refused: {tokens[:3]} would reach a host")
    script = tokens[1].replace("\\", "/") if len(tokens) > 1 else ""
    script = script.removeprefix(str(ROOT).replace("\\", "/") + "/")
    if script == REMOTE_SIM:  # sim hosts by role or by capability only, never a cell or site host
        opt = lambda k: tokens[tokens.index(k) + 1] if k in tokens[:-1] else None  # noqa: E731
        host, need = opt("--host"), opt("--needs")
        if "--sha" not in tokens or not (host or need) or host not in (None, *TWIN_HOSTS) or not set((need or "x").split(",")) <= {*host_caps.CAPABILITIES, "x"}:
            raise Refused(f"refused: remote_sim host {host} / needs {need} is not one of {TWIN_HOSTS} or a capability")
    subs = ALLOWED.get(script, "nope")
    if subs == "nope" or (subs is not None and (len(tokens) < 3 or tokens[2] not in subs)):
        raise Refused(f"refused: {' '.join(tokens[1:3])} is not a loop command (no arm, no ssh, no capture/batch/live)")


def digest(path) -> str | None:
    p = Path(path)
    if p.is_file():
        return hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    if p.is_dir():
        h = hashlib.sha256()
        for f in sorted(x for x in p.rglob("*") if x.is_file()):
            h.update(f.relative_to(p).as_posix().encode() + f.read_bytes())
        return h.hexdigest()[:16]
    return None


JOB_SCHEMA, JOB_KINDS = "rosy.omx-compute-job.v1", ("sim_verify", "sim_episodes", "train", "eval")
JOB_STATES = ("queued", "waiting_for_host", "running", "done", "failed")


TEACHER, SKILL, POLICY = "tools/sim/omx_two_arm_teacher.py", "tools/sim/omx_two_arm_skill.py", "tools/sim/omx_two_arm_policy.py"
JOB_TOOLS = {"sim_verify": {(TEACHER, "validate")}, "sim_episodes": {(TEACHER, "run"), (SKILL, None)},
             "train": {(POLICY, "round")}, "eval": {(POLICY, "evaluate")}}  # (script, subcommand or None = any) a remote_sim "cmd --" may start with, by kind


def job_command_ok(kind, payload) -> bool:
    """The remote command is one allowed OMX tool call: optional MUJOCO_GL=egl, python or a host_caps interpreter, the kind's script and
    subcommand, then plain words (no shell metacharacter, no second command, no pipe or substitution)."""
    rest = payload.removeprefix("MUJOCO_GL=egl ")
    for py in ("python", "python3", *(host_caps.python(c) for c in ("mujoco_egl", "lerobot"))):
        if rest.startswith(py + " "):
            rest = rest[len(py) + 1:]
            break
    else:
        return False
    words = rest.split()
    return bool(words) and re.fullmatch(r"[\w ./:=,@+-]+", rest) is not None and \
        ((words[0], words[1] if len(words) > 1 else None) in JOB_TOOLS[kind] or (words[0], None) in JOB_TOOLS[kind])


def compute_job(kind, code_sha, inputs, argv, requires, outputs, state="queued") -> dict:
    """A compute job spec (D-793: it asks for a run, it never runs one). argv is one allowed tool CLI (guard); for remote_sim it names
    the same sha and --needs as the spec, so the existing remote_sim/remote_job path places and runs it on a host that probes with
    every required capability (placed_job says which; none yet = waiting_for_host)."""
    job = dict(schema=JOB_SCHEMA, kind=kind, code_sha=code_sha, inputs=[dict(path=str(p), digest=digest(p)) for p in inputs],
               argv=[str(t) for t in argv], requires=sorted(requires), outputs=[str(o) for o in outputs], state=state)
    validate_job(job)
    return job


def validate_job(job) -> None:
    bad = []
    if not isinstance(job, dict) or job.get("schema") != JOB_SCHEMA:
        raise Refused(f"refused: not a {JOB_SCHEMA}")
    argv = job.get("argv") if isinstance(job.get("argv"), list) else []
    sha = job.get("code_sha")
    bad += [f"kind {job.get('kind')}"] * (job.get("kind") not in JOB_KINDS) + [f"state {job.get('state')}"] * (job.get("state") not in JOB_STATES)
    bad += ["code_sha"] * (not (isinstance(sha, str) and len(sha) == 40 and set(sha) <= set("0123456789abcdef")))
    bad += ["requires"] * (not (isinstance(job.get("requires"), list) and set(job["requires"]) <= set(host_caps.CAPABILITIES)))
    bad += ["inputs (path and digest each)"] * (not all(isinstance(i, dict) and i.get("path") and i.get("digest") for i in job.get("inputs", [None])))
    bad += ["outputs"] * (not (isinstance(job.get("outputs"), list) and job["outputs"]))
    if bad:
        raise Refused(f"refused: compute job has bad {', '.join(bad)}")
    guard(argv)
    toks = [str(t) for t in argv]
    if toks[1].replace("\\", "/").removeprefix(str(ROOT).replace("\\", "/") + "/") == REMOTE_SIM:
        opt = lambda k: toks[toks.index(k) + 1] if k in toks[:-1] else ""  # noqa: E731
        if opt("--sha") != sha or opt("--needs").split(",") != (job["requires"] or [""]):
            raise Refused("refused: remote_sim --sha/--needs must equal the job's code_sha/requires")
        i = toks.index("cmd") if "cmd" in toks else -1  # a job rides remote_sim only as one allowed tool call, never a bench or a shell line
        if i < 0 or toks[i + 1:i + 2] != ["--"] or len(toks) != i + 3 or not job_command_ok(job["kind"], toks[-1]):
            raise Refused(f"refused: a {job['kind']} job's remote command must be one of {sorted(f'{s} {c or chr(42)}' for s, c in JOB_TOOLS[job['kind']])} with plain arguments")


def placed_job(job, caps_by_host) -> dict:
    """Which probed hosts (name -> capability names, host_caps.KNOWN) can take the job; no host = waiting_for_host (the honest state until the GPU host exists)."""
    validate_job(job)
    hosts = sorted(h for h, caps in caps_by_host.items() if set(job["requires"]) <= set(caps))
    return dict(state="queued" if hosts else "waiting_for_host", hosts=hosts)


def write_job(path, job) -> None:
    validate_job(job)
    Path(path).write_text(json.dumps(job, indent=1) + "\n", encoding="utf-8")


def read_job(path) -> dict:
    job = json.loads(Path(path).read_text(encoding="utf-8"))
    validate_job(job)
    return job


def code_sha() -> str:
    def git(*a):
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    return git("rev-parse", "HEAD") + ("+dirty" if git("status", "--porcelain", "--", "tools", "deploy") else "")


def is_live_store(path: Path) -> bool:
    live = os.environ.get("ROSY_SITE_STORE")
    resolved = path.resolve()
    return "choices.json" in (path.name, resolved.name) or bool(live and resolved == Path(live).resolve())


class Loop:
    def __init__(self, a, runner=None):
        self.a, self.runner, self.n = a, runner or self.subprocess_runner, 0
        self.run_dir, self.py, self.sha = Path(a.run_dir), a.python, None
        # a stub runner never reaches a real git repo: stage only for real unless stage_files was swapped in on purpose
        self.stubbed = runner is not None and stage_files is _REAL_STAGE_FILES
        self.stage_files = (lambda *_: "<wip sha>") if self.stubbed else stage_files

    @staticmethod
    def subprocess_runner(argv):
        r = subprocess.run(argv, cwd=ROOT, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        return r.returncode, r.stdout

    def tool(self, script, *args):
        missing = ROOT / script
        if not missing.exists():
            raise SystemExit(f"{script} is not on this branch (it lives on fix/omx-tier-measured-proof-v5); land both branches first, nothing was faked")
        return [self.py, script, *map(str, args)]

    def stage(self, name, inputs, steps, outputs, copy=(), after=None):
        """steps: [(argv, stdout_file|None)] or callables returning that list at run time (they read earlier steps' files)."""
        self.n += 1
        d = self.run_dir / f"{self.n:02d}-{name}"
        steps = steps(d) if callable(steps) else steps
        if not self.a.run:
            print(f"## {d.name}")
            for src, dst in copy:
                print(f"  copy {src} -> {dst}")
            for argv, out in [x for st in steps for x in (st() if callable(st) else [st])]:
                guard(argv)
                print("  " + " ".join(map(str, argv)) + (f" > {out}" if out else ""))
            return d
        d.mkdir(parents=True, exist_ok=True)
        self.sha = self.sha or code_sha()
        import shutil
        for src, dst in copy:
            shutil.copytree(src, dst, dirs_exist_ok=True)
        ran = []
        for step in steps:
            for argv, out in (step() if callable(step) else [step]):
                guard(argv)
                rc, text = self.runner(argv)
                if out:
                    Path(out).parent.mkdir(parents=True, exist_ok=True)
                    Path(out).write_text(text or "", encoding="utf-8")
                ran.append(dict(argv=[str(t) for t in argv], rc=rc, stdout=str(out) if out else None))
                if rc:
                    self.manifest(d, name, inputs, ran, outputs)
                    raise SystemExit(f"stage {name} stopped: {' '.join(map(str, argv[1:3]))} returned {rc} (see {d / 'manifest.json'})")
        if after:
            after()
        self.manifest(d, name, inputs, ran, outputs)
        return d

    def manifest(self, d, name, inputs, ran, outputs):
        doc = dict(stage=name, preset=self.a.preset, at=time.strftime("%Y-%m-%dT%H:%M:%S"), code_sha=self.sha, python=self.py,
                   inputs=[dict(path=str(p), sha256=digest(p)) for p in inputs],
                   commands=ran, outputs=[dict(path=str(p), sha256=digest(p)) for p in outputs])
        (d / "manifest.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")

    # -- stages -------------------------------------------------------------------------------------------------------------
    def r2s(self, twin=None, dr_next=None, prev=None):
        a = self.a
        prev = prev or a.prev
        d0 = self.run_dir / f"{self.n + 1:02d}-r2s"
        cap, snap = d0 / "capture", d0 / "capture" / "snapshot.json"
        opts = [*(["--twin", twin] if twin else []), *(["--dr-next", dr_next] if dr_next else [])]
        m = self.tool(R2S, "measure", cap, *(["--prev", prev] if prev and not a.fresh else []), "--preset", a.preset, *opts,
                      *(["--camera-moved-ok"] if a.camera_moved_ok else []))
        steps = [(m, d0 / "measure.json")] + ([(self.tool(R2S, "diff", prev, snap, "--preset", a.preset, *opts), d0 / "diff.json")] if prev else [])
        return self.stage("r2s", [a.capture, *([prev] if prev else []), *[x for x in (twin, dr_next) if x]], steps, [snap, d0 / "diff.json"],
                          copy=[(a.capture, cap)]), snap

    def rank(self, measured_snapshot=None):
        a = self.a
        d0 = self.run_dir / f"{self.n + 1:02d}-rank"
        choices = [f"preset={a.preset}", *a.choice]
        flags = [x for c in choices for x in ("--choice", c)]
        snapshot = measured_snapshot or a.snapshot
        bound = ["--snapshot", snapshot] if snapshot else []
        steps = []
        if a.snapshot and measured_snapshot is None:
            steps.append((self.tool(R2S, "sim", a.snapshot, "--sha", self.sha or code_sha(), "--out", d0 / "sim", "--preset", a.preset,
                                    *[x for c in a.choice for x in ("--choice", c)]), d0 / "sim.json"))
        if a.run_sweep:
            steps.append((self.tool(SWEEP, "run", "--out", a.sweep, *flags, *bound, *(["--dr", a.dr_next] if a.dr_next else [])), d0 / "sweep.txt"))
        steps.append((self.tool(SWEEP, "rank", a.sweep, *bound), d0 / "rank.md"))
        return self.stage("rank", [x for x in (snapshot, a.dr_next) if x] + ([] if a.run_sweep else [a.sweep]), steps, [a.sweep])

    def offer(self, measured_snapshot=None):
        a = self.a
        store = Path(a.store)
        if is_live_store(store) or a.site_store:
            raise Refused(f"refused: {store} is a live site target; use a local review copy")
        snapshot = measured_snapshot or a.snapshot
        bound = ["--snapshot", snapshot] if snapshot else []
        step = self.tool(SWEEP, "offers", a.sweep, "--preset", a.preset, *bound, "--merge", store)
        return self.stage("offer", [a.sweep, *([snapshot] if snapshot else [])], [(step, None)], [store])

    def ingest(self, join_only=False):
        """join_only (the twin stage): make joined.json and stop; the sweep is not needed and not touched."""
        a = self.a
        d0 = self.run_dir / f"{self.n + 1:02d}-ingest"
        joined = d0 / "joined.json"

        def after_join():
            paths = [e["episode"]["path"] for e in json.loads(joined.read_text(encoding="utf-8")).get("joined", []) if e["status"] == "ok"]
            return [(self.tool(SWEEP, "ingest", a.sweep, "--attempts", a.attempts, "--joined", joined, *(["--stack-check", a.stack_check] if a.stack_check else []),
                               *(["--episodes", *paths] if paths else []), *(["--cell", a.cell] if a.cell and paths else [])), d0 / "ingest.out")]
        join = self.tool(JOIN, a.attempts, *(["--episodes", a.episodes] if a.episodes else []))
        if not self.a.run:  # the plan shows the second command with its episode list still to come
            after_join = lambda: [(self.tool(SWEEP, "ingest", a.sweep, "--attempts", a.attempts, "--joined", joined, "--episodes", "<ok episodes of joined.json>",  # noqa: E731
                                              *(["--cell", a.cell] if a.cell else [])), d0 / "ingest.out")]
        if join_only:
            return self.stage("ingest", [a.attempts], [(join, joined)], [joined]), joined, None
        return self.stage("ingest", [x for x in (a.attempts, a.stack_check, a.sweep) if x], [(join, joined), after_join],
                          [joined, Path(a.sweep) / "real_outcomes.jsonl", Path(a.sweep) / "dr_next.json", Path(a.sweep) / "ingest.json"]), \
            joined, Path(a.sweep) / "dr_next.json"

    def gate(self):
        """The sysid task gate with the real outcomes: refuses a candidate whose sim predicts the real attempts worse than base's, never promotes.
        Inputs: the sweep dir (trials.jsonl + real_outcomes.jsonl from ingest) and the fit candidates. Real rows need no physics tag."""
        a = self.a
        miss = [f for f in ("fit", "candidate", "base_stack", "stack", "grasp") if not getattr(a, f)]
        if miss:
            raise SystemExit(f"gate needs --{', --'.join(m.replace('_', '-') for m in miss)}")
        real, trials = Path(a.sweep) / "real_outcomes.jsonl", Path(a.sweep) / "trials.jsonl"
        if a.run and not (real.exists() and trials.exists()):
            raise SystemExit(f"gate stopped: {real if trials.exists() else trials} is missing; run rank and ingest on this sweep first")
        d0 = self.run_dir / f"{self.n + 1:02d}-gate"
        step = self.tool(SYSID, "task", a.fit, "--candidate", a.candidate, "--base-stack", a.base_stack, "--stack", a.stack,
                         "--grasp", a.grasp, "--real", real, "--sweep", a.sweep, *(["--base", a.base_physics] if a.base_physics else []))
        return self.stage("gate", [a.fit, real, trials, a.base_stack, a.stack, a.grasp], [(step, d0 / "verdict.json")], [a.fit, d0 / "verdict.json"])

    def twin(self, joined):
        """Replay and report on a remote sim host (MuJoCo is not on the laptop); --local-twin runs omx_twin here instead."""
        a = self.a
        d0 = self.run_dir / f"{self.n + 1:02d}-twin"
        eps = lambda: [e["episode"] for e in json.loads(Path(joined).read_text(encoding="utf-8")).get("joined", []) if e["status"] == "ok"]  # noqa: E731
        if a.local_twin:
            def replays():
                selected = eps()
                if not selected:
                    raise Refused("no verified episodes joined; replay and calibration feedback cannot run")
                return [(self.tool(TWIN, "replay", e["path"], "--cell", a.cell, "--out", d0 / e["id"]), None) for e in selected]
            if not a.run:
                replays = lambda: [(self.tool(TWIN, "replay", "<each ok episode of joined.json>", "--cell", a.cell, "--out", d0 / "<id>"), None)]  # noqa: E731
            return self.stage("twin", [joined], [replays, (self.tool(TWIN, "report", d0), d0 / "report.md")], [d0]), d0
        py = f"MUJOCO_GL=egl {host_caps.python('mujoco_egl')}"
        where = ["--host", a.twin_host] if a.twin_host else ["--needs", "mujoco_egl"]  # no host named: any sim host that probes with MuJoCo EGL
        remote = lambda sha, ids: [self.py, REMOTE_SIM, *where, "--sha", sha, "--minutes", "40", "--log-dir", d0 / "remote", "cmd", "--", (  # noqa: E731
            f"mkdir -p $OUT/twin && for e in {' '.join(ids)}; do {py} tools/sim/omx_twin.py replay {EP_PREFIX}$e --cell {shlex.quote(str(a.cell))} --out $OUT/twin/$e || exit 1; done; "
            f"{py} tools/sim/omx_twin.py report $OUT/twin > $OUT/twin/report.md")]

        def ship():
            if not a.run:
                return [(remote("<wip commit of the joined episodes>", ["<id>"]), None)]
            ok = eps()
            if not ok:
                return []  # nothing to replay: bring_back stops with the reason, no remote job is started
            files = {f"{EP_PREFIX}{e['id']}/{f.relative_to(e['path']).as_posix()}": f for e in ok for f in sorted(Path(e["path"]).rglob("*")) if f.is_file()}
            sha = self.stage_files(ROOT, "HEAD", files, EP_PREFIX, "loop-twin")  # stage_files resolves HEAD to the full code sha
            return [(remote(sha, [e["id"] for e in ok]), None)]

        def bring_back():
            out = d0 / "remote" / "out" / "twin"
            if self.stubbed:  # the stub runner started no remote job, so there is nothing to bring back
                return
            if not list(out.glob("*/twin.json")):
                raise SystemExit(f"stage twin stopped: no twin.json came back under {out} (no ok episode in joined.json, or the remote replay wrote none)")
            import shutil
            shutil.copytree(out, d0, dirs_exist_ok=True)
        return self.stage("twin", [joined], [ship], [d0], after=bring_back), d0

    def feedback(self, twin_dir=None):
        """Aggregate real outcomes + optional twin outputs into feedback_report.json and dr_next.json."""
        a = self.a
        d0 = self.run_dir / f"{self.n + 1:02d}-feedback"
        twin = twin_dir or a.twin
        step = self.tool(FEEDBACK, a.attempts, *(["--twin-dir", str(twin)] if twin else []), "--out-dir", d0)
        return self.stage("feedback", [x for x in (a.attempts, twin) if x], [(step, d0 / "feedback.stdout")],
                          [d0 / "feedback_report.json", d0 / "dr_next.json"]), d0 / "dr_next.json"

    def promote(self, feedback_report=None):
        """Aggregate mix/round/shadow/feedback/L3 evidence into promotion_receipt.json."""
        a = self.a
        d0 = self.run_dir / f"{self.n + 1:02d}-promote"
        fb = feedback_report or a.feedback_report
        pairs = (("--mix-manifest", a.mix_manifest), ("--round-json", a.round_json), ("--shadow-jsonl", a.shadow_jsonl),
                 ("--feedback-report", fb), ("--l3-verdicts", a.l3_verdicts), ("--l3-attempts", a.l3_attempts))
        args = [item for flag, val in pairs if val for item in (flag, val)] + ["--out-dir", d0]
        inputs = [x for x in (a.mix_manifest, a.round_json, a.shadow_jsonl, fb, a.l3_verdicts, a.l3_attempts) if x]
        step = self.tool(PROMOTE, *args)
        return self.stage("promote", inputs, [(step, d0 / "promote.stdout")], [d0 / "promotion_receipt.json"]), d0 / "promotion_receipt.json"


def build(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("stage", choices=["r2s", "rank", "offer", "ingest", "gate", "twin", "feedback", "promote", "all"])
    p.add_argument("--run-dir", required=True)
    p.add_argument("--preset", default=PRESET, help="same preset (and so map frame) in every stage")
    p.add_argument("--choice", action="append", default=[], help="extra key=value Layout choice for sim/run")
    p.add_argument("--twin-host", choices=TWIN_HOSTS, help="twin: pin the remote_sim role that replays (never a cell or site host); default: placed by capability mujoco_egl")
    p.add_argument("--local-twin", action="store_true", help="twin: run omx_twin here (needs MuJoCo) instead of on the remote sim host")
    p.add_argument("--python", default=sys.executable)
    p.set_defaults(run=False)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--plan", "--dry-run", dest="run", action="store_false", help="print the commands only (default)")
    g.add_argument("--run", dest="run", action="store_true", help="execute them")
    for f in ("capture", "prev", "twin", "dr-next", "sweep", "snapshot", "store", "attempts", "stack-check", "episodes", "cell", "fit", "candidate", "base-stack", "stack", "grasp", "base-physics",
              "mix-manifest", "round-json", "shadow-jsonl", "feedback-report", "l3-verdicts", "l3-attempts"):
        p.add_argument("--" + f)
    p.add_argument("--camera-moved-ok", action="store_true")
    p.add_argument("--fresh", action="store_true", help="r2s: measure without --prev (the diff still uses it); for a --prev read in another map frame, which the map gate refuses to refit from")
    p.add_argument("--run-sweep", action="store_true", help="rank: also run the sweep (--sweep is its out dir)")
    p.add_argument("--site-store", action="store_true", help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    need = dict(r2s=["capture"], rank=["sweep"], offer=["sweep", "store"], ingest=["sweep", "attempts"], gate=["sweep", "fit", "candidate", "base_stack", "stack", "grasp"], twin=["cell"], feedback=["attempts"],
                promote=["round_json"], all=["capture", "sweep", "store"])[a.stage]
    miss = [f for f in need if not getattr(a, f)]
    if miss:
        p.error(f"{a.stage} needs --{', --'.join(miss)}")
    return a


def main(argv=None, runner=None):
    a = build(argv)
    loop = Loop(a, runner)
    s = a.stage
    if s == "r2s":
        loop.r2s(a.twin, a.dr_next)
    elif s == "rank":
        loop.rank()
    elif s == "offer":
        loop.offer()
    elif s == "ingest":
        loop.ingest()
    elif s == "gate":
        loop.gate()
    elif s == "twin":
        if not a.attempts:
            raise SystemExit("twin replays the joined episodes: pass --attempts (and --episodes) so the join is made first")
        loop.twin(loop.ingest(join_only=True)[1])
    elif s == "feedback":
        loop.feedback()
    elif s == "promote":
        loop.promote()
    else:
        if a.camera_moved_ok:
            raise Refused("all requires an accepted calibration; use r2s for camera diagnostics")
        _, snap = loop.r2s(a.twin, a.dr_next)
        loop.rank(snap)
        loop.offer(snap)
        if a.attempts:
            if not a.cell:
                raise SystemExit("--attempts needs --cell for the twin stage")
            _, joined, dr = loop.ingest()
            if a.fit:
                loop.gate()
            _, twin_dir = loop.twin(joined)
            loop.a.capture = a.capture
            loop.r2s(twin_dir, dr, prev=snap)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
