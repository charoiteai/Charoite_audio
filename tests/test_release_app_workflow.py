"""Исполняемые тесты шагов Resolve и Attach в .github/workflows/release-app.yml.

Тесты берут фактический скрипт (YAML anchor) из workflow и запускают его с
локальной заглушкой `gh` (без сети и токенов), проверяя матрицу состояний
релизных ассетов macOS (включая посторонние ассеты других платформ), гейт
PR #375, валидацию тегов, гонки, повторы, ошибки `gh` и явное восстановление
через `workflow_dispatch`.
"""
from __future__ import annotations

import json
import os
import pathlib
import stat
import subprocess
import sys

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
RELEASE_APP_YML = ROOT / ".github" / "workflows" / "release-app.yml"

CORE_NAMES = (
    "Charoite.dmg",
    "Charoite.dmg.sha256",
    "Charoite.app.zip",
    "Charoite.app.zip.sha256",
)
SIG_NAMES = (
    "Charoite.app.zip.manifest",
    "Charoite.app.zip.manifest.sig",
)


def _step(step_name: str) -> dict:
    wf = yaml.safe_load(RELEASE_APP_YML.read_text(encoding="utf-8"))
    for step in wf["jobs"]["build-app"]["steps"]:
        if step.get("name") == step_name:
            return step
    raise AssertionError(f"шаг {step_name!r} не найден в release-app.yml")


def _asset(name: str, size: int = 1024, state: str = "uploaded") -> dict:
    return {"name": name, "size": size, "state": state}


def _core_assets() -> list[dict]:
    return [_asset(name, size=100 + i) for i, name in enumerate(CORE_NAMES)]


def _sig_assets() -> list[dict]:
    return [_asset(name, size=50 + i) for i, name in enumerate(SIG_NAMES)]


FAKE_GH_SCRIPT = """#!{python}
import json, os, pathlib, sys

state_path = pathlib.Path(os.environ["FAKE_GH_STATE"])
log_path = pathlib.Path(os.environ["FAKE_GH_LOG"])
args = sys.argv[1:]
with log_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")

state = json.loads(state_path.read_text(encoding="utf-8"))

def save():
    state_path.write_text(json.dumps(state), encoding="utf-8")

if args[:2] == ["release", "list"]:
    fail_rc = state.get("fail_list_rc")
    if fail_rc:
        print("gh release list error", file=sys.stderr)
        sys.exit(fail_rc)
    raw = state.get("raw_list")
    if raw is not None:
        sys.stdout.write(raw)
        sys.exit(0)
    tags = state.get("list_tags", [])
    print(json.dumps([{"tagName": t} for t in tags]))
    sys.exit(0)

if args[:2] == ["release", "view"]:
    idx = state.get("view_calls", 0)
    state["view_calls"] = idx + 1
    save()
    raw_seq = state.get("raw_view_seq")
    if raw_seq and idx < len(raw_seq) and raw_seq[idx] is not None:
        sys.stdout.write(raw_seq[idx])
        sys.exit(0)
    fail_views = state.get("fail_view_calls", [])
    if idx in fail_views or state.get("fail_view_rc"):
        print("gh release view error", file=sys.stderr)
        sys.exit(state.get("fail_view_rc") or 1)
    json_fields = ""
    if "--json" in args:
        json_fields = args[args.index("--json") + 1]
    if json_fields == "body":
        raw_body = state.get("raw_body")
        if raw_body is not None:
            sys.stdout.write(raw_body)
            sys.exit(0)
        print(json.dumps({"body": state.get("body", "Release notes")}))
        sys.exit(0)
    if json_fields != "isPrerelease,assets":
        sys.exit(2)
    print(json.dumps({
        "isPrerelease": state["isPrerelease"],
        "assets": state["assets"],
    }))
    sys.exit(0)

if args[:2] == ["release", "edit"]:
    if state.get("fail_edit_rc"):
        print("gh release edit error", file=sys.stderr)
        sys.exit(state["fail_edit_rc"])
    if "--prerelease" in args:
        if not state.get("ignore_prerelease_edit", False):
            state["isPrerelease"] = True
    if "--notes-file" in args:
        notes = pathlib.Path(args[args.index("--notes-file") + 1]).read_text(encoding="utf-8")
        state["body"] = notes
    save()
    sys.exit(0)

if args[:2] == ["release", "delete-asset"]:
    if state.get("fail_delete_rc"):
        print("gh release delete-asset error", file=sys.stderr)
        sys.exit(state["fail_delete_rc"])
    target_name = args[3]
    removed = False
    new_assets = []
    for item in state["assets"]:
        if not removed and item.get("name") == target_name:
            removed = True
            continue
        new_assets.append(item)
    if not removed:
        print(f"asset not found: {target_name}", file=sys.stderr)
        sys.exit(1)
    state["assets"] = new_assets
    if state.get("reappear_sig_after_delete"):
        state["assets"].append({"name": "Charoite.app.zip.manifest", "size": 77, "state": "uploaded"})
    save()
    sys.exit(0)

if args[:2] == ["release", "upload"]:
    if state.get("fail_upload_rc"):
        print("gh release upload error", file=sys.stderr)
        sys.exit(state["fail_upload_rc"])
    clobber = "--clobber" in args
    files = [a for a in args[3:] if not a.startswith("-") and a != state.get("repo", "org/repo")]
    for fpath in files:
        p = pathlib.Path(fpath)
        name = p.name
        size = p.stat().st_size
        existing = [a for a in state["assets"] if a.get("name") == name]
        if existing and not clobber:
            print(f"asset already exists: {name}", file=sys.stderr)
            sys.exit(1)
        state["assets"] = [a for a in state["assets"] if a.get("name") != name]
        overrides = state.get("upload_overrides", {}).get(name, {})
        if overrides.get("skip"):
            continue
        state["assets"].append({
            "name": name,
            "size": overrides.get("size", size),
            "state": overrides.get("state", "uploaded"),
        })
    for extra in state.get("inject_after_upload", []):
        state["assets"].append(extra)
    if state.get("clear_prerelease_after_upload"):
        state["isPrerelease"] = False
    save()
    sys.exit(0)

print(f"unsupported gh args: {args}", file=sys.stderr)
sys.exit(2)
"""


def _setup_fake_gh(tmp_path: pathlib.Path, initial_state: dict) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    gh_path = bin_dir / "gh"
    gh_path.write_text(FAKE_GH_SCRIPT.replace("{python}", sys.executable, 1), encoding="utf-8")
    gh_path.chmod(gh_path.stat().st_mode | stat.S_IXUSR)
    state_path = tmp_path / "gh_state.json"
    log_path = tmp_path / "gh_log.jsonl"
    state = {"repo": "org/repo", "isPrerelease": True, "assets": [], "body": "Notes", **initial_state}
    state_path.write_text(json.dumps(state), encoding="utf-8")
    log_path.write_text("", encoding="utf-8")
    return bin_dir, state_path, log_path


def _read_calls(log_path: pathlib.Path) -> list[list[str]]:
    text = log_path.read_text(encoding="utf-8").strip()
    return [json.loads(line) for line in text.splitlines()] if text else []


def _parse_github_output(path: pathlib.Path) -> dict[str, str]:
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                out[k] = v
    return out


def _run_resolve(
    tmp_path: pathlib.Path,
    state: dict,
    *,
    event_name: str = "release",
    event_tag: str = "v0.106.0",
    input_tag: str = "",
) -> tuple[subprocess.CompletedProcess, dict[str, str], dict, list[list[str]]]:
    bin_dir, state_path, log_path = _setup_fake_gh(tmp_path, state)
    gh_out = tmp_path / "github_output.txt"
    gh_out.write_text("", encoding="utf-8")
    step = _step("Resolve tag and decide")
    env = {
        "PATH": f"{bin_dir}:{os.path.dirname(sys.executable)}:/usr/bin:/bin",
        "FAKE_GH_STATE": str(state_path),
        "FAKE_GH_LOG": str(log_path),
        "GITHUB_OUTPUT": str(gh_out),
        "STAGE": str(step["env"]["STAGE"]),
        "GH_TOKEN": "stub",
        "EVENT_NAME": event_name,
        "EVENT_TAG": event_tag,
        "INPUT_TAG": input_tag,
        "REPO": "org/repo",
    }
    res = subprocess.run(
        ["bash", "-c", str(step["run"])],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert "syntax error" not in res.stderr, res.stderr
    return res, _parse_github_output(gh_out), json.loads(state_path.read_text(encoding="utf-8")), _read_calls(log_path)


def _prepare_build_files(work_dir: pathlib.Path, empty_name: str | None = None) -> None:
    build_dir = work_dir / "app" / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    for name in CORE_NAMES:
        data = b"" if name == empty_name else f"payload:{name}\n".encode("utf-8")
        (build_dir / name).write_bytes(data)


def _run_attach(
    tmp_path: pathlib.Path,
    state: dict,
    *,
    event_name: str = "release",
    tag: str = "v0.106.0",
    signing: str = "false",
    notary: str = "false",
    create_files: bool = True,
    empty_file: str | None = None,
) -> tuple[subprocess.CompletedProcess, dict, list[list[str]]]:
    bin_dir, state_path, log_path = _setup_fake_gh(tmp_path, state)
    runner_temp = tmp_path / "runner_temp"
    runner_temp.mkdir(exist_ok=True)
    if create_files:
        _prepare_build_files(tmp_path, empty_name=empty_file)
    step = _step("Attach to release")
    env = {
        "PATH": f"{bin_dir}:{os.path.dirname(sys.executable)}:/usr/bin:/bin",
        "FAKE_GH_STATE": str(state_path),
        "FAKE_GH_LOG": str(log_path),
        "RUNNER_TEMP": str(runner_temp),
        "STAGE": str(step["env"]["STAGE"]),
        "GH_TOKEN": "stub",
        "EVENT_NAME": event_name,
        "TAG": tag,
        "REPO": "org/repo",
        "SIGNING": signing,
        "NOTARY": notary,
    }
    res = subprocess.run(
        ["bash", "-c", str(step["run"])],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert "syntax error" not in res.stderr, res.stderr
    return res, json.loads(state_path.read_text(encoding="utf-8")), _read_calls(log_path)


# ─── Resolve tag and decide ──────────────────────────────────────────────────


def test_resolve_auto_no_releases_skips(tmp_path):
    res, out, _, calls = _run_resolve(tmp_path, {"list_tags": []}, event_name="workflow_run", event_tag="")
    assert res.returncode == 0, res.stderr
    assert out == {"build": "false"}
    assert calls == [["release", "list", "--repo", "org/repo", "--exclude-drafts", "--limit", "1", "--json", "tagName"]]


def test_resolve_auto_zero_of_six_starts_initial_build_ignoring_other_platform_assets(tmp_path):
    extra = [
        _asset("Charoite-Windows-Pilot-x86_64.zip"),
        _asset("Charoite-Windows-Pilot-x86_64.zip.sha256", state="starter", size=0),
        _asset("Charoite-Linux.AppImage"),
        _asset("Charoite.dmg.bak"),
        _asset("Charoite.app.zip.manifest.sig.old"),
    ]
    res, out, st, calls = _run_resolve(
        tmp_path, {"isPrerelease": True, "assets": extra, "list_tags": ["v0.106.0"]},
        event_name="workflow_run", event_tag="",
    )
    assert res.returncode == 0, res.stderr
    assert out == {"tag": "v0.106.0", "build": "true"}
    assert st["isPrerelease"] is True
    assert not any(c[:2] == ["release", "edit"] for c in calls)


@pytest.mark.parametrize("bad_tag", [
    "",
    "   ",
    "-v0.106.0",
    "--prerelease",
    "v0.106.0\nbuild=true",
    "v0.106.0\r",
    "v0.106.0\t1",
    "v0.106.0\x1b[31m",
    "v0.106.0\x7f",
])
def test_resolve_and_attach_reject_dash_control_and_empty_tags(tmp_path, bad_tag):
    res_r, out_r, _, calls_r = _run_resolve(
        tmp_path / "r", {}, event_name="workflow_dispatch", event_tag="", input_tag=bad_tag,
    )
    assert res_r.returncode != 0
    assert out_r.get("build") != "true"
    assert calls_r == [], "некорректный тег обязан отсекаться ДО любого вызова gh"

    res_a, _, calls_a = _run_attach(tmp_path / "a", {}, event_name="workflow_dispatch", tag=bad_tag)
    assert res_a.returncode != 0
    assert calls_a == []


def test_resolve_rejects_bad_tag_returned_by_gh_release_list(tmp_path):
    res, out, _, calls = _run_resolve(
        tmp_path, {"list_tags": ["--evil"]}, event_name="workflow_run", event_tag="",
    )
    assert res.returncode != 0
    assert out.get("build") != "true"
    assert len(calls) == 1 and calls[0][:2] == ["release", "list"]


def test_resolve_auto_four_valid_without_signature_stays_prerelease_and_skips(tmp_path):
    res, out, st, calls = _run_resolve(tmp_path, {"isPrerelease": True, "assets": _core_assets()})
    assert res.returncode == 0, res.stderr
    assert out == {"tag": "v0.106.0", "build": "false"}
    assert st["isPrerelease"] is True
    assert not any(c[:2] == ["release", "edit"] for c in calls)


def test_resolve_auto_stable_four_without_signature_hides_and_verifies(tmp_path):
    res, out, st, calls = _run_resolve(tmp_path, {"isPrerelease": False, "assets": _core_assets()})
    assert res.returncode == 0, res.stderr
    assert out == {"tag": "v0.106.0", "build": "false"}
    assert st["isPrerelease"] is True
    assert ["release", "edit", "v0.106.0", "--repo", "org/repo", "--prerelease"] in calls
    assert calls[-1] == ["release", "view", "v0.106.0", "--repo", "org/repo", "--json", "isPrerelease,assets"]


def test_resolve_auto_six_valid_stable_skips_without_hiding(tmp_path):
    res, out, st, calls = _run_resolve(
        tmp_path, {"isPrerelease": False, "assets": _core_assets() + _sig_assets()},
    )
    assert res.returncode == 0, res.stderr
    assert out == {"tag": "v0.106.0", "build": "false"}
    assert st["isPrerelease"] is False
    assert not any(c[:2] == ["release", "edit"] for c in calls)


@pytest.mark.parametrize("label,assets", [
    ("single-dmg-only", [_asset("Charoite.dmg")]),
    ("three-of-four", [_asset(n) for n in CORE_NAMES[:3]]),
    ("non-uploaded-state", [_asset(n) for n in CORE_NAMES[:3]] + [_asset("Charoite.app.zip.sha256", state="starter")]),
    ("zero-size", [_asset(n) for n in CORE_NAMES[:3]] + [_asset("Charoite.app.zip.sha256", size=0)]),
    ("bool-size", [_asset(n) for n in CORE_NAMES[:3]] + [{"name": "Charoite.app.zip.sha256", "size": True, "state": "uploaded"}]),
    ("duplicate-core", _core_assets() + [_asset("Charoite.dmg", size=5)]),
    ("manifest-without-sig", _core_assets() + [_asset("Charoite.app.zip.manifest")]),
    ("sig-without-manifest", _core_assets() + [_asset("Charoite.app.zip.manifest.sig")]),
    ("invalid-sig-zero-size", _core_assets() + [_asset("Charoite.app.zip.manifest"), _asset("Charoite.app.zip.manifest.sig", size=0)]),
    ("sig-pair-without-full-core", [_asset("Charoite.dmg")] + _sig_assets()),
])
def test_resolve_auto_partial_or_invalid_fails_closed_with_recovery_hint(tmp_path, label, assets):
    res, out, st, calls = _run_resolve(tmp_path, {"isPrerelease": False, "assets": assets})
    assert res.returncode != 0, f"{label}: ожидался ненулевой отказ"
    assert out.get("build") != "true", f"{label}: автосборка запрещена на частичных файлах"
    # Неполный или неподписанный stable обязан быть скрыт в pre-release ДО отказа.
    assert st["isPrerelease"] is True, f"{label}: неполный stable не был скрыт в pre-release"
    assert ["release", "edit", "v0.106.0", "--repo", "org/repo", "--prerelease"] in calls
    assert "Восстановление:" in res.stderr and "sign_release_manifest.py" in res.stderr


@pytest.mark.parametrize("state,kwargs", [
    ({"fail_list_rc": 1}, {"event_name": "workflow_run", "event_tag": ""}),
    ({"raw_list": "not-json"}, {"event_name": "workflow_run", "event_tag": ""}),
    ({"raw_list": "{}"}, {"event_name": "workflow_run", "event_tag": ""}),
    ({"raw_list": '[{"tagName":null}]'}, {"event_name": "workflow_run", "event_tag": ""}),
    ({"list_tags": ["v1", "v2"]}, {"event_name": "workflow_run", "event_tag": ""}),
    ({"fail_view_rc": 1}, {}),
    ({"raw_view_seq": ["{bad-json"]}, {}),
    ({"raw_view_seq": [json.dumps({"isPrerelease": "true", "assets": []})]}, {}),
    ({"raw_view_seq": [json.dumps({"isPrerelease": True, "assets": None})]}, {}),
    ({"isPrerelease": False, "assets": _core_assets(), "ignore_prerelease_edit": True}, {}),
    ({"isPrerelease": False, "assets": _core_assets(), "fail_edit_rc": 1}, {}),
])
def test_resolve_fails_closed_on_gh_errors_unreadable_json_or_unverified_hide(tmp_path, state, kwargs):
    res, out, _, _ = _run_resolve(tmp_path, state, **kwargs)
    assert res.returncode != 0
    assert out.get("build") != "true"


def test_resolve_workflow_dispatch_allows_manual_rebuild_and_hides_incomplete_stable(tmp_path):
    res, out, st, calls = _run_resolve(
        tmp_path, {"isPrerelease": False, "assets": [_asset("Charoite.dmg")] + _sig_assets()},
        event_name="workflow_dispatch", event_tag="", input_tag="v0.106.0",
    )
    assert res.returncode == 0, res.stderr
    assert out == {"tag": "v0.106.0", "build": "true"}
    assert st["isPrerelease"] is True
    assert ["release", "edit", "v0.106.0", "--repo", "org/repo", "--prerelease"] in calls

    empty_res, empty_out, _, _ = _run_resolve(
        tmp_path, {}, event_name="workflow_dispatch", event_tag="", input_tag="",
    )
    assert empty_res.returncode != 0
    assert empty_out.get("build") != "true"


# ─── Attach to release ───────────────────────────────────────────────────────


def test_attach_auto_uploads_four_without_clobber_verifies_and_keeps_other_platform_assets(tmp_path):
    other = [_asset("Charoite-Windows-Pilot-x86_64.zip"), _asset("Charoite-Linux.AppImage")]
    res, st, calls = _run_attach(tmp_path, {"isPrerelease": True, "assets": other}, event_name="workflow_run")
    assert res.returncode == 0, res.stderr
    upload_calls = [c for c in calls if c[:2] == ["release", "upload"]]
    assert len(upload_calls) == 1
    assert "--clobber" not in upload_calls[0], "автозагрузка не имеет права передавать --clobber"
    assert not any(c[:2] == ["release", "delete-asset"] for c in calls), "авто никогда не удаляет подпись"
    assert {a["name"] for a in st["assets"]} == set(CORE_NAMES) | {a["name"] for a in other}
    assert st["isPrerelease"] is True
    assert st["body"].startswith("Notes\n\n---\nСборка подписана ad-hoc")


@pytest.mark.parametrize("raw", ["{}", "null", '{"body":null}', '{"body":false}', '{"body":[]}', "{"])
def test_attach_never_replaces_notes_on_invalid_response(tmp_path, raw):
    res, st, calls = _run_attach(tmp_path, {"raw_body": raw})
    assert res.returncode != 0
    assert st["body"] == "Notes"
    assert calls[-1][-2:] == ["--json", "body"]
    assert not any("--notes-file" in call for call in calls)


def test_attach_empty_notes_accept_signed_build_notice(tmp_path):
    res, st, calls = _run_attach(tmp_path, {"body": ""}, signing="true", notary="true")
    assert res.returncode == 0, res.stderr
    assert "Сборка подписана Developer ID" in st["body"]
    assert sum("--notes-file" in call for call in calls) == 1


@pytest.mark.parametrize("label,initial_state,expect_hidden", [
    ("existing-core-asset", {"isPrerelease": True, "assets": [_asset("Charoite.dmg")]}, True),
    ("existing-signature", {"isPrerelease": True, "assets": [_asset("Charoite.app.zip.manifest")]}, True),
    ("stable-empty-before-auto", {"isPrerelease": False, "assets": []}, True),
    ("already-signed-six-stable", {"isPrerelease": False, "assets": _core_assets() + _sig_assets()}, False),
])
def test_attach_auto_refuses_preexisting_or_stable_without_overwrite_or_delete(
    tmp_path, label, initial_state, expect_hidden,
):
    res, st, calls = _run_attach(tmp_path, initial_state, event_name="release")
    assert res.returncode != 0, label
    assert not any(c[:2] == ["release", "upload"] for c in calls), label
    assert not any(c[:2] == ["release", "delete-asset"] for c in calls), label
    assert st["isPrerelease"] is expect_hidden, label


def test_attach_auto_fails_when_post_upload_check_sees_incomplete_or_concurrent_signing(tmp_path):
    # 1. Один из четырёх остался starter / не загрузился после upload.
    res1, _, calls1 = _run_attach(
        tmp_path / "p1",
        {"isPrerelease": True, "assets": [], "upload_overrides": {"Charoite.app.zip": {"state": "starter"}}},
        event_name="workflow_run",
    )
    assert res1.returncode != 0
    assert not any(c[:2] == ["release", "delete-asset"] for c in calls1)

    # 2. Конкурентное подписание во время автозагрузки: не удаляем подпись, падаем явно.
    res2, st2, calls2 = _run_attach(
        tmp_path / "p2",
        {"isPrerelease": True, "assets": [], "inject_after_upload": [_asset("Charoite.app.zip.manifest")]},
        event_name="workflow_run",
    )
    assert res2.returncode != 0
    assert "конкурентное подписание" in res2.stderr
    assert not any(c[:2] == ["release", "delete-asset"] for c in calls2)
    assert any(a["name"] == "Charoite.app.zip.manifest" for a in st2["assets"])

    # 3. Конкурентное снятие prerelease во время автозагрузки: прячем обратно и падаем.
    res3, st3, _ = _run_attach(
        tmp_path / "p3",
        {"isPrerelease": True, "assets": [], "clear_prerelease_after_upload": True},
        event_name="workflow_run",
    )
    assert res3.returncode != 0
    assert st3["isPrerelease"] is True

    # 4. Пустой локальный файл: отказ до любого вызова gh.
    res4, _, calls4 = _run_attach(tmp_path / "p4", {}, empty_file="Charoite.dmg")
    assert res4.returncode != 0
    assert calls4 == []


def test_attach_workflow_dispatch_hides_cleans_stale_sig_clobbers_and_verifies(tmp_path):
    other = [_asset("Charoite-Windows-Pilot-x86_64.zip")]
    res, st, calls = _run_attach(
        tmp_path,
        {"isPrerelease": False, "assets": _core_assets() + _sig_assets() + other, "body": "Notes\nСборка подписана"},
        event_name="workflow_dispatch",
    )
    assert res.returncode == 0, res.stderr
    ops = [c[:2] for c in calls]
    hide_idx = ops.index(["release", "edit"])
    del_indices = [i for i, op in enumerate(ops) if op == ["release", "delete-asset"]]
    upload_idx = ops.index(["release", "upload"])
    assert len(del_indices) == 2
    assert hide_idx < min(del_indices) < max(del_indices) < upload_idx
    assert "--clobber" in calls[upload_idx]
    assert st["isPrerelease"] is True
    assert {a["name"] for a in st["assets"]} == set(CORE_NAMES) | {"Charoite-Windows-Pilot-x86_64.zip"}
    # Строка о режиме подписи уже была в body — notes-file не перезаписывается.
    assert not any("--notes-file" in c for c in calls)


def test_attach_workflow_dispatch_recovers_partial_and_rejects_concurrent_signing_or_unverified_hide(tmp_path):
    # 1. Восстановление частичного набора (1 DMG + битый .manifest без .sig).
    res1, st1, calls1 = _run_attach(
        tmp_path / "d1",
        {"isPrerelease": True, "assets": [_asset("Charoite.dmg", size=0), _asset("Charoite.app.zip.manifest", state="starter")]},
        event_name="workflow_dispatch",
    )
    assert res1.returncode == 0, res1.stderr
    deleted = [c[3] for c in calls1 if c[:2] == ["release", "delete-asset"]]
    assert deleted == ["Charoite.app.zip.manifest"]
    assert {a["name"] for a in st1["assets"]} == set(CORE_NAMES)

    # 2. Конкурентное подписание прямо после удаления устаревшей пары — отказ ДО upload.
    res2, st2, calls2 = _run_attach(
        tmp_path / "d2",
        {"isPrerelease": True, "assets": _core_assets() + _sig_assets(), "reappear_sig_after_delete": True},
        event_name="workflow_dispatch",
    )
    assert res2.returncode != 0
    assert not any(c[:2] == ["release", "upload"] for c in calls2)
    assert st2["isPrerelease"] is True

    # 3. Не подтверждён --prerelease — отказ ДО delete-asset и upload.
    res3, _, calls3 = _run_attach(
        tmp_path / "d3",
        {"isPrerelease": False, "assets": _core_assets() + _sig_assets(), "ignore_prerelease_edit": True},
        event_name="workflow_dispatch",
    )
    assert res3.returncode != 0
    assert not any(c[:2] == ["release", "delete-asset"] for c in calls3)
    assert not any(c[:2] == ["release", "upload"] for c in calls3)


@pytest.mark.parametrize("fault", [
    {"fail_view_calls": [1]},
    {"fail_delete_rc": 1},
    {"raw_view_seq": [None, json.dumps({"isPrerelease": True, "assets": _core_assets()})]},
])
def test_manual_rebuild_refuses_changed_signature_or_failed_cleanup(tmp_path, fault):
    res, _, calls = _run_attach(
        tmp_path, {"assets": _core_assets() + _sig_assets(), **fault}, event_name="workflow_dispatch",
    )
    assert res.returncode != 0
    assert not any(c[:2] == ["release", "upload"] for c in calls)
    if "fail_delete_rc" not in fault:
        assert not any(c[:2] == ["release", "delete-asset"] for c in calls)


def test_attach_handles_missing_local_files_and_failed_upload(tmp_path):
    res, _, calls = _run_attach(tmp_path / "missing", {}, create_files=False)
    assert res.returncode != 0
    assert not calls
    res, st, calls = _run_attach(tmp_path / "upload", {"fail_upload_rc": 1})
    assert res.returncode != 0
    assert st["isPrerelease"] is True
    assert calls[-1][:2] == ["release", "upload"]
