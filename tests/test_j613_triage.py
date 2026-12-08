"""`j613 triage` (tools/j613/triage.py): the rule catalogue and the fix list.

Two kinds of test:
- the catalogue cannot drift: every rule cites a file that exists, and that file still
  holds, at the cited line, a string (C printf format, Python f-string, shell string) that
  can print the rule's example line, and the rule's pattern matches that example;
- the triage itself on synthetic reports: one per rule, a crash log, an all-good log, an
  empty file, a collect-style .tar.gz, and that Wi-Fi names and passwords never come out.
"""
import io
import json
import re
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.j613 import triage  # noqa: E402

RULES = triage.RULES
needs_m1n1 = pytest.mark.skipif(not (ROOT / "m1n1_windows/src/hv_dchid.c").exists(),
                                reason="m1n1_windows submodule not checked out")


# ---------------------------------------------------------------------------------------
# Strings in source files, as regexes of what they can print
# ---------------------------------------------------------------------------------------
_C_ESC = {"n": "\n", "t": "\t", '"': '"', "\\": "\\", "'": "'", "r": "\r", "0": "\0"}
_PRINTF = re.compile(r"%[-+ #0]*(\*|\d+)?(\.(\*|\d+))?(hh|h|ll|l|z|j|t)?([diouxXcspf%])")


def _c_literals(text):
    """Groups of adjacent C string literals ("a" "b" -> "ab") in a statement."""
    groups, i, cur = [], 0, None
    while i < len(text):
        c = text[i]
        if c == '"':
            j, buf = i + 1, []
            while j < len(text) and text[j] != '"':
                if text[j] == "\\" and j + 1 < len(text):
                    buf.append(_C_ESC.get(text[j + 1], text[j + 1]))
                    j += 2
                    continue
                buf.append(text[j])
                j += 1
            cur = (cur or "") + "".join(buf)
            i = j + 1
            continue
        if cur is not None and not c.isspace():
            groups.append(cur)
            cur = None
        i += 1
    if cur is not None:
        groups.append(cur)
    return groups


def _c_regex(fmt):
    out, pos = [], 0
    for m in _PRINTF.finditer(fmt):
        out.append(re.escape(fmt[pos:m.start()]))
        conv = m.group(5)
        out.append("%" if conv == "%" else
                   r"-?\d+" if conv in "diu" else
                   r"(0x)?[0-9a-fA-F]+" if conv == "p" else
                   r"[0-9a-fA-F]+" if conv in "xX" else
                   r"[0-7]+" if conv == "o" else
                   r"[-\d.]+" if conv == "f" else ".*?")
        pos = m.end()
    out.append(re.escape(fmt[pos:]))
    return "".join(out)


def _py_literals(text):
    """String literals of Python source, f-string fields as a wildcard marker."""
    groups = []
    for m in re.finditer(r"""(?<![A-Za-z0-9_])([fFrRbB]{0,2})("([^"\\]|\\.)*"|'([^'\\]|\\.)*')""",
                         text):
        prefix, body = m.group(1).lower(), m.group(2)[1:-1]
        body = body.replace("\\n", "\n").replace('\\"', '"').replace("\\'", "'")
        if "f" in prefix:
            body = re.sub(r"\{[^{}]*(\{[^{}]*\}[^{}]*)*\}", "\x00", body)
        groups.append(body)
    return groups


def _py_regex(lit):
    return ".*?".join(re.escape(p) for p in lit.split("\x00"))


def _sh_literals(text):
    """Shell "..." and '...' strings; $(...), $VAR and ${...} as a wildcard marker."""
    groups, i = [], 0
    while i < len(text):
        c = text[i]
        if c == "'":
            j = text.find("'", i + 1)
            j = len(text) if j < 0 else j
            groups.append(text[i + 1:j].replace("\\n", "\n").replace("%s", "\x00"))
            i = j + 1
        elif c == '"':
            j, buf = i + 1, []
            while j < len(text) and text[j] != '"':
                if text[j] == "\\" and j + 1 < len(text):
                    buf.append(text[j + 1])
                    j += 2
                elif text.startswith("$(", j):
                    depth, j = 1, j + 2
                    while j < len(text) and depth:
                        depth += {"(": 1, ")": -1}.get(text[j], 0)
                        j += 1
                    buf.append("\x00")
                elif text[j] == "$":
                    j += 1
                    if j < len(text) and text[j] == "{":
                        j = text.find("}", j) + 1
                    else:
                        while j < len(text) and (text[j].isalnum() or text[j] in "_*@#?"):
                            j += 1
                    buf.append("\x00")
                else:
                    buf.append(text[j])
                    j += 1
            groups.append("".join(buf))
            i = j + 1
        else:
            i += 1
    return groups


def source_regexes(src):
    """Regexes for every string the statement at `src` (file:line) can print."""
    path, line = src.rsplit(":", 1)
    lines = (ROOT / path).read_text(encoding="utf-8", errors="replace").splitlines()
    n = int(line)
    assert 1 <= n <= len(lines), f"{src}: the file has {len(lines)} lines"
    if path.endswith((".c", ".h")):
        stmt = []
        for ln in lines[n - 1:n + 7]:  # a printf continues until its ';'
            stmt.append(ln)
            if ln.rstrip().endswith(";") or ln.rstrip().endswith("{"):
                break
        lits = _c_literals("\n".join(stmt))
        return [_c_regex(g.rstrip("\n")) for g in lits]
    if path.endswith(".py"):
        text = "\n".join(lines[n - 1:n + 3])
        return [_py_regex(g.rstrip("\n")) for g in _py_literals(text)]
    text = lines[n - 1]
    return [_py_regex(g.replace("%s", "\x00").rstrip("\n")) for g in _sh_literals(text)]


def assert_cited(src, example, kind="literal"):
    assert src, "rule without a source"
    path = src.rsplit(":", 1)[0]
    assert (ROOT / path).is_file(), f"cited file {path} does not exist"
    if kind == "pattern":
        n = int(src.rsplit(":", 1)[1])
        text = (ROOT / path).read_text(encoding="utf-8").splitlines()[n - 1]
        key = example.split()[0]
        assert key in text, f"{src} no longer holds {key!r}"
        return
    regs = source_regexes(src)
    assert any(re.search(r, example, re.S) for r in regs), (
        f"{src}: no string there can print {example!r}; strings found: {regs}")


# ---------------------------------------------------------------------------------------
# The catalogue
# ---------------------------------------------------------------------------------------
def test_rule_ids_unique_and_fields_valid():
    ids = [r["id"] for r in RULES]
    assert len(ids) == len(set(ids))
    for r in RULES:
        assert r["verdict"] in (triage.FAIL, triage.WARN, triage.OK, triage.INFO), r["id"]
        assert r["kind"] in ("match", "expect", "min"), r["id"]
        assert r["part"] in triage.PARTS, r["id"]
        assert r["msg"] and len(r["msg"]) <= 100, r["id"]
        for p in (r["pattern"], r["when"], r["unless"]):
            if p:
                re.compile(p)
        if r["verdict"] == triage.FAIL:
            assert r["next"], f"{r['id']}: a problem needs a next step"


@needs_m1n1
@pytest.mark.parametrize("rule", RULES, ids=[r["id"] for r in RULES])
def test_rule_source_still_prints_its_line(rule):
    """The cited line still holds a string that prints the example, and the pattern
    matches the example: the catalogue cannot drift away from the code."""
    assert_cited(rule["src"], rule["ex"], rule["src_kind"])
    assert re.search(rule["pattern"], rule["ex"], re.M), rule["id"]
    if rule["when"]:
        assert_cited(rule["when_src"], rule["when_ex"])
        assert re.search(rule["when"], rule["when_ex"], re.M), rule["id"]


def test_drift_check_catches_a_wrong_citation(tmp_path):
    with pytest.raises(AssertionError):
        assert_cited("m1n1_windows/src/hv_dchid.c:1", "dchid: MTP not running")
    with pytest.raises(AssertionError):
        assert_cited("scripts/no-such-file.sh:1", "x")


def test_extractors():
    assert re.search(_c_regex("lid: %u SMC reads failed in a row: x %s\n"),
                     "lid: 5 SMC reads failed in a row: x foo\n")
    assert _c_literals('printf("a %d" "b\\n", x ? "on" : "off");') == ["a %db\n", "on", "off"]
    assert re.search(_py_regex(_py_literals('print(f"CPU clocks: {d(m)} (x)")')[0]),
                     "CPU clocks: auto (x)")
    lits = _sh_literals('fail "keyboard: $(last "x" | sed \'s/a//\') end"; ok \'[ok] %s\'')
    assert lits[0] == "keyboard: \x00 end"


# ---------------------------------------------------------------------------------------
# Triage on synthetic logs
# ---------------------------------------------------------------------------------------
def run(tmp_path, text, name="hv.log"):
    f = tmp_path / name
    f.write_text(text)
    return triage.triage(f)


def ids(res):
    return [f["id"] for f in res["findings"]]


GOOD = """\
preflight validation      : OK
CPU frequency preflight: clusters raised to their configured performance states
J613 trackpad firmware staged: /x/firmware/tpmtfw-j613.bin (412345 bytes)
Starting guest...
MCC: Initialized T8122 MCCs (2 instances, 4 planes, 8 channels)
MCC: TZ windows cover iBoot's ADT TZ carveouts (2 of 2 listed)
hv_mtp: MTP running
dchid: trackpad firmware staged (412345 bytes)
dchid: AVHD device at 0x5300000000, GSIV 65
dchid: trackpad 12194 x 7408 (1/100 mm), x -6097..6097 y -3704..3704
dchid: bring-up done after 812 ms (keyboard ready, trackpad ready)
HV: guest runtime ready; boot tick 1000Hz -> 250Hz
""" + "".join("HV: Entering guest secondary %d at 0x1000\n" % i for i in range(1, 8)) + """\
dchid: avhd guest read MAGIC (AppleMtpInput PrepareHardware ran)
dchid: avhd guest read STATUS (driver readiness poll)
dchid: avhd guest popped its first report (driver drains input)
"""

CRASH = """\
preflight validation      : OK
Windows lid switch + power button: on (SMC events) (hv.log 'lid:')
J613 trackpad firmware staged: /x/firmware/tpmtfw-j613.bin (412345 bytes)
Starting guest...
dchid: AVHD device at 0x5300000000, GSIV 65
lid: lid switch + power button ON (SMC events (NTAP) + MSLD/bHLD every 1 s), setup 120 us
HV: Entering guest secondary 1 at 0x1000
Exception: SError
L2C_ERR_ADR: 0x103fbbdc140
L2C_ERR_ADR is inside TZ carveout 0x103fbb00000..0x103fc000000
Unhandled exception, rebooting...
"""


def test_all_good_log_has_no_problems(tmp_path):
    res = run(tmp_path, GOOD)
    assert res["problems"] == 0 and res["warnings"] == 0, res["findings"]
    assert res["verdict"] == "no problems found"
    assert "Windows keyboard driver started" in res["ok"]
    assert "trackpad up" in res["ok"]
    assert "trackpad fw on" in res["switches_run"]
    out = triage.format_text(res)
    assert out.splitlines()[0] == "j613 triage: no problems found"
    assert "j613 collect" in out  # a bare hv.log: the report file is the next step


def test_crash_log_comes_first_with_its_fix(tmp_path):
    res = run(tmp_path, CRASH)
    got = ids(res)
    assert got[:3] == ["serror", "serror-tz", "m1n1-exc"], got
    assert res["verdict"].startswith("%d problems" % res["problems"])
    # a crash with experimental switches on names them
    assert "crash-switches" in got
    cs = [f for f in res["findings"] if f["id"] == "crash-switches"][0]
    assert "j613 lid off" in cs["next"]
    # trackpad firmware was on: the fix renames it
    assert res["next"][0] == "j613 mtp off"
    assert any("tpmtfw-j613.bin.off" in n for n in res["next"])
    assert res["next"][-2:] == ["j613 again", triage.SEND]
    # the lid expectation does not pile on after a crash
    assert "lid-win" not in got
    lines = triage.format_text(res).splitlines()
    assert lines[0].startswith("j613 triage: ") and "problem" in lines[0]
    assert lines.index("problems:") < [i for i, l in enumerate(lines) if "SError" in l][0]


def test_empty_file(tmp_path):
    res = run(tmp_path, "")
    assert ids(res) == ["empty-log"]
    assert res["problems"] == 1
    assert "j613 doctor" in res["next"][0]


def test_problems_ordered_crash_then_boot_then_subsystems(tmp_path):
    log = ("preflight validation      : OK\nStarting guest...\n"
           "battery: Windows battery ON (SMC read-only, 60 s refresh)\n"
           "kbdlight: cannot power up /arm-io/fpwm1, off\n"
           "HV BUGCHECK: seen_by_cpu=2 code=0x9f P1=0x3 P2=0x0 P3=0x0 P4=0x0\n")
    res = run(tmp_path, log)
    probs = [f for f in res["findings"] if f["verdict"] == "fail"]
    groups = [f["group"] for f in probs]
    assert groups == sorted(groups)
    assert probs[0]["id"] == "bugcheck" and "0x9f" in probs[0]["message"]
    assert "no-smp" not in ids(res)  # the bugcheck explains it


def test_boot_stage_failures(tmp_path):
    res = run(tmp_path, "preflight validation      : OK\nsomething\n")
    assert "no-start" in ids(res)
    res = run(tmp_path, "Starting guest...\n")
    assert "no-smp" in ids(res)
    res = run(tmp_path, "Starting guest...\nHV: Entering guest secondary 1 at 0x1\n")
    assert "drv-none" in ids(res)
    assert any("fewer than 7" in i for i in res["info"])


@needs_m1n1
@pytest.mark.parametrize("rule", RULES, ids=[r["id"] for r in RULES])
def test_each_rule_fires_on_its_example(tmp_path, rule):
    """One synthetic log per rule: the rule's example (and its condition) fires it."""
    if rule["verdict"] == triage.INFO and rule["sub"] == "switch":
        log = rule["ex"] + "\n"
    elif rule["kind"] == "expect":
        log = (rule["when_ex"] + "\n") if rule["when"] else "Starting guest...\nother line\n"
        if rule["id"] == "no-start":
            log = "preflight validation      : OK\n"
    elif rule["kind"] == "min":
        log = "Starting guest...\n" + rule["ex"] + "\n"
    else:
        log = rule["ex"] + "\n"
    name = {"summary": "summary.txt", "console": "console.log", "input": "input.txt",
            "doctor": "doctor.txt"}.get(rule["part"], "hv.log")
    res = run(tmp_path, log, name)
    every = [f["id"] for f in res["findings"]]
    every += [f for f in res["ok"]] + res["info"] + res["switches_run"]
    fired = rule["id"] in ids(res) or triage._fill(rule["msg"], re.search(
        rule["pattern"], rule["ex"], re.M) if rule["kind"] == "match" else None) in every
    assert fired, (rule["id"], res)


def test_expect_rule_quiet_when_line_present(tmp_path):
    res = run(tmp_path, "dchid: trackpad firmware staged (1 bytes)\n"
                        "dchid: trackpad 1 x 1 (1/100 mm), x 0..1 y 0..1\n")
    assert "tp-never" not in ids(res)
    res = run(tmp_path, "dchid: trackpad firmware staged (1 bytes)\n")
    assert "tp-never" in ids(res)


def test_counts_and_where(tmp_path):
    res = run(tmp_path, "x\n" + "dchid: bad checksum (iface 2 ch 0x11 len 64)\n" * 3)
    f = [f for f in res["findings"] if f["id"] == "bad-checksum"][0]
    assert f["count"] == 3 and f["where"] == "hv.log:2"
    assert "(x3)" in triage.format_text(res)


SECRET_NET, SECRET_PW = "MyHomeNet5G", "hunter2-secret"


def test_never_prints_wifi_name_or_password(tmp_path):
    log = (f'Wi-Fi: 1 saved network(s) "{SECRET_NET}": scanning, joining the strongest\n'
           f'wlan: probe (PCIe link, chip id, cores, OTP)\n'
           f'wlan: scan: "{SECRET_NET}" -40 dBm on channel 36, WPA2, 1 access point(s)\n'
           f'wlan: join "{SECRET_NET}" (WPA2) failed: handshake timeout (wrong password?)\n'
           f'Wi-Fi join "{SECRET_NET}": FAILED\n'
           f'WARNING: Wi-Fi bring-up skipped (ValueError: bad "{SECRET_NET}")\n'
           f"HV UNHANDLED SYNC: cpu=0 password={SECRET_PW} ssid {SECRET_NET}\n"
           f"Traceback (most recent call last):\n"
           f"  wifi password {SECRET_PW}\n")
    (tmp_path / "rep").mkdir()
    (tmp_path / "rep" / "hv.log").write_text(log)
    (tmp_path / "rep" / "status.txt").write_text(
        f'MTP        : on\nWi-Fi net  : "{SECRET_NET}"\nWi-Fi nets : "{SECRET_NET}" (1)\n'
        f"lid        : on (experimental)\n")
    (tmp_path / "rep" / "doctor.txt").write_text(
        f"  [FAIL] wifi password {SECRET_PW} for {SECRET_NET}\n"
        f"         fix: j613 wifi add \"{SECRET_NET}\"\n")
    res = triage.triage(tmp_path / "rep")
    for out in (triage.format_text(res, verbose=True), json.dumps(res)):
        assert SECRET_NET not in out and SECRET_PW not in out, out
    assert "wifi-handshake" in ids(res)
    assert res["switches_status"] == ["lid on"]


def test_clean():
    assert triage.clean('join "Net" failed') == 'join "..." failed'
    assert triage.clean("x password=abc def") == "x password [cut]"
    assert triage.clean("PSK 1234") == "PSK [cut]"
    assert len(triage.clean("a" * 500)) <= 110


def make_report(tmp_path, hv, status="MTP        : on\nsensors    : on (experimental)\n",
                summary="J613 run 20261208-230102  |  m1n1 abc1234 mu def5678 root 0123456\n"
                        "status: runner exited (Air crashed, rebooted or disconnected)\n"):
    name = "j613-report-20261208-231500"
    tgz = tmp_path / (name + ".tar.gz")
    files = {"hv.log": hv, "status.txt": status, "input.txt": "  [FAIL] ignored\n",
             "doctor.txt": "  [ok]   watcher running\n  [FAIL] repo 2 commit(s) behind origin (x)\n"
                           "         fix: j613 pull\n  [FAIL] Air not at 'Running proxy...' "
                           "(no /dev/cu.usbmodem*)\n         fix: cold-boot the Air\n",
             "repo.txt": "collected: x\n--- installed build (dist/j613/debug-uart/MANIFEST.json)\n"
                         '{"m1n1_windows_commit": "1234567890", "mu_commit": "abcdef0123", '
                         '"root_commit": "fedcba9876", "source_dirty": false}\n--- installed\n',
             "run/FOLDER": "runs/20261208-230102\n", "run/summary.txt": summary}
    with tarfile.open(tgz, "w:gz") as t:
        for n, text in files.items():
            data = text.encode()
            ti = tarfile.TarInfo(f"{name}/{n}")
            ti.size = len(data)
            t.addfile(ti, io.BytesIO(data))
    return tgz


def test_collect_report_tarball(tmp_path):
    tgz = make_report(tmp_path, GOOD)
    res = triage.triage(tgz)
    got = ids(res)
    assert "run-exited" in got
    assert "input-fail" not in got  # hv.log is there: input.txt is not read
    assert [f["message"] for f in res["findings"] if f["id"] == "doctor-fail"] == [
        "setup: repo 2 commit(s) behind origin (x)"]
    assert "j613 pull" in res["next"]
    assert res["next"].index("j613 pull") < res["next"].index(triage.SEND)
    assert res["build"] == "m1n1 1234567 mu abcdef0 root fedcba9"
    assert res["run"] == "runs/20261208-230102"
    assert res["switches_status"] == ["sensors on"]
    assert not any("collect" in n for n in res["next"])


def test_input_txt_alone(tmp_path):
    res = run(tmp_path, "-- m1n1 side\n  [FAIL] MTP coprocessor not running (no keyboard/trackpad"
                        " possible)\n  [ok]   AVHD page mapped\n", "input.txt")
    assert ids(res) == ["input-fail"]


def test_cli_text_json_and_default(tmp_path):
    tgz = make_report(tmp_path, CRASH)
    env = dict(**__import__("os").environ, J613_COLLECT_DIR=str(tmp_path))
    p = subprocess.run([sys.executable, str(ROOT / "tools/j613/triage.py")], env=env,
                       capture_output=True, text=True)
    assert p.returncode == 1, p.stderr
    assert p.stdout.splitlines()[0].startswith("j613 triage: ")
    assert tgz.name in p.stdout
    p = subprocess.run([sys.executable, str(ROOT / "tools/j613/triage.py"), "--json", str(tgz)],
                       capture_output=True, text=True)
    data = json.loads(p.stdout)
    assert data["problems"] >= 2 and data["findings"][0]["id"] == "serror"
    for f in data["findings"]:
        assert {"id", "verdict", "sub", "message", "next", "src"} <= set(f)
    p = subprocess.run([sys.executable, str(ROOT / "tools/j613/triage.py"),
                        str(tmp_path / "missing.log")], capture_output=True, text=True)
    assert p.returncode == 2


def test_j613_dispatch_has_triage_arm():
    text = (ROOT / "scripts/j613").read_text()
    assert re.search(r"^    #: triage .*\n(    #:  .*\n)*    triage\)", text, re.M)
    p = subprocess.run(["sh", str(ROOT / "scripts/j613"), "triage", "--rules"],
                       capture_output=True, text=True)
    assert p.returncode == 0 and "serror" in p.stdout
