"""お知らせのメールのテスト（テスト指示書 9章 T-R31〜T-R33。GitHub Issue #96）。本物のサーバーにはつながない。"""

import smtplib
import subprocess
import sys

import pytest

import errors
import new_meeting
import notice_mail
import run_pipeline
import setting
from errors import CODES, PEOPLE, ToolError

AT = "@"  # 公開前の検査に、メールアドレスとして見つからないようにする
TO_USER, TO_ADMIN, SENDER = (f"{name}{AT}example.com" for name in ("user", "admin", "sender"))
SECRET_WORD = "abcd efgh\u00a0ijkl mnop"  # Google の画面から写すと、切れ目がふつうの空白でないことがある
RECORDING = "20261210_見本の会議"


@pytest.fixture
def values(monkeypatch, tmp_path):
    """宛先を登録した設定。送らない印を外し、ログは一時フォルダに置く。"""
    values = {**setting.DEFAULTS, "notify_user_mail": TO_USER, "notify_admin_mail": TO_ADMIN}
    monkeypatch.delenv(errors.NO_POPUP)
    monkeypatch.setattr(notice_mail, "load", lambda *a: values)
    monkeypatch.setattr(notice_mail, "LOGS", tmp_path / "logs")
    return values


@pytest.fixture
def sent(values, monkeypatch):
    """送ったメール（宛先・題名・本文）の一覧。"""
    out = []
    monkeypatch.setitem(notice_mail.SENDERS, "Gmail", lambda m, timeout: out.append((m["To"], m["Subject"], m.get_content())))
    return out


@pytest.mark.parametrize("code", ["U202", "S302", "A101", "R102"])
def test_T_R31_error_goes_only_to_the_person_who_fixes_it(sent, tmp_path, code):
    from run_status import RunStatus

    path = tmp_path / RECORDING / RECORDING
    path.parent.mkdir()
    run_pipeline.record_failure(RunStatus(path), ToolError(code, f"{RECORDING}.m4a を C:\\会議\\ で読めません"))
    assert [to for to, _, _ in sent] == {"U": [TO_USER], "S": [TO_ADMIN]}.get(code[0], [])
    for _, title, body in sent:
        assert code in title and all(w in body for w in (code, CODES[code][1], CODES[code][2], PEOPLE[code[0]]))
        assert RECORDING not in title + body and "C:" not in body


def test_T_R31_done_is_sent_once_and_can_be_turned_off(sent, values):
    notice_mail.mail_done("①〜③")
    assert [to for to, _, _ in sent] == [TO_USER] and "①〜③が終わりました" in sent[0][2]
    values["mail_on_done"] = "送らない"
    notice_mail.mail_done("①〜③")
    assert len(sent) == 1
    values["mail_sender"] = "送らない"
    notice_mail.mail_failure({"code": "U202"})
    values.update(mail_sender="Gmail", notify_user_mail="", mail_on_done="送る")
    notice_mail.mail_failure({"code": "U202"})
    notice_mail.mail_done("①〜③")
    assert len(sent) == 1


@pytest.mark.parametrize(("options", "expected"), [([], 1), (["--then-minutes"], 0), (["--estimate"], 0)])
def test_T_R31_pipeline_tells_the_end_unless_minutes_follow(sent, monkeypatch, tmp_path, options, expected):
    audio = tmp_path / "a.m4a"
    audio.touch()
    monkeypatch.setattr(run_pipeline, "transcript_stem", lambda name: tmp_path / name)
    monkeypatch.setattr(run_pipeline, "choose_job", lambda args, src: run_pipeline.Job(src, None, None, "テキストのみ", False, "", "a"))
    for name in ("print_estimate", "run", "wake", "restart_stopped"):
        monkeypatch.setattr(run_pipeline, name, lambda *a: None)
    monkeypatch.setattr(sys, "argv", ["run_pipeline.py", str(audio), *options])
    run_pipeline.main()
    assert len(sent) == expected


@pytest.mark.parametrize(("returncode", "title"), [(0, "処理が終わりました"), (0xC0000017, "処理が止まりました（S301）")])
def test_T_R31_minutes_step(sent, monkeypatch, tmp_path, returncode, title):
    folder = tmp_path / "minutes" / RECORDING

    class Claude:
        pid = 2**22 + 54321

        def __init__(self, *a, **kw):
            folder.mkdir(parents=True)

        def wait(self):
            (folder / f"{RECORDING}_議事録.docx").write_bytes(b"PK")
            return returncode

    monkeypatch.setattr(new_meeting, "minutes_ready", lambda *a: True)
    monkeypatch.setattr(new_meeting, "claude_command", lambda *a: ["claude"])
    monkeypatch.setattr(new_meeting, "model_call", lambda model: model)
    monkeypatch.setattr(new_meeting.subprocess, "Popen", Claude)
    new_meeting.run_minutes(tmp_path / f"{RECORDING}.m4a", "sonnet", tmp_path / "transcripts", tmp_path / "minutes")
    assert [t for _, t, _ in sent] == [f"議事録作成ツール：{title}"]
    assert RECORDING not in "".join(sent[0])


class Server:
    """偽の Gmail のサーバー。"""
    made, wrong, refused = [], None, {}

    def __init__(self, host, port, local_hostname, timeout):
        Server.made.append(self)
        self.how = (host, port, local_hostname, timeout)
        if isinstance(Server.wrong, OSError):
            raise Server.wrong

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, address, password):
        self.account = (address, password)
        if Server.wrong:
            raise Server.wrong

    def send_message(self, message):
        self.message = message
        return Server.refused


@pytest.fixture
def gmail(values, monkeypatch, tmp_path):
    for key in notice_mail.GMAIL_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(setting, "ROOT", tmp_path)
    monkeypatch.setattr(notice_mail.smtplib, "SMTP_SSL", Server)
    monkeypatch.setattr(Server, "made", [])
    monkeypatch.setattr(Server, "wrong", None)
    monkeypatch.setattr(Server, "refused", {})
    return tmp_path / ".env"


def log_of(tmp_path) -> str:
    return (tmp_path / "logs" / notice_mail.MAIL_LOG).read_text(encoding="utf-8")


def test_T_R32_gmail_is_used_with_the_word_in_this_pc(gmail, monkeypatch, tmp_path):
    gmail.write_text(f"GMAIL_ADDRESS={SENDER}\nOPENAI_API_KEY=x # 説明\nOPENAI_API_KEY=\n GMAIL_APP_PASSWORD = '{SECRET_WORD}'\n", encoding="utf-8-sig")
    assert notice_mail.gmail_ready() and setting.secret("OPENAI_API_KEY") == "x"
    notice_mail.mail_failure({"code": "S302"})
    server = Server.made[-1]
    assert server.how == ("smtp.gmail.com", 465, "localhost", 20) and server.account == (SENDER, "abcdefghijklmnop")
    assert server.message["From"] == SENDER and server.message["To"] == TO_ADMIN
    assert "送りました" in log_of(tmp_path)
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "other")  # 環境変数が先
    notice_mail.mail_failure({"code": "S302"})
    assert Server.made[-1].account == (SENDER, "other")
    monkeypatch.setenv(errors.NO_POPUP, "1")
    notice_mail.mail_failure({"code": "S302"})
    assert len(Server.made) == 2
    assert set(setting.CHOICES["mail_sender"]) == {*notice_mail.SENDERS, setting.NOT_SEND}


@pytest.mark.parametrize(("wrong", "shown"), [
    (smtplib.SMTPAuthenticationError(535, b"5.7.8 " + SENDER.encode()), "Gmail に入れませんでした"),
    (smtplib.SMTPRecipientsRefused({TO_ADMIN: (550, b"no")}), "宛先が受け付けられません"),
    (smtplib.SMTPServerDisconnected("x"), "SMTPServerDisconnected"), (TimeoutError("x"), "TimeoutError")])
def test_T_R32_failure_to_send_does_not_stop_the_work(gmail, monkeypatch, tmp_path, capsys, wrong, shown):
    gmail.write_text(f"GMAIL_ADDRESS={SENDER}\nGMAIL_APP_PASSWORD={SECRET_WORD}\n", encoding="utf-8")
    monkeypatch.setattr(Server, "wrong", wrong)
    notice_mail.mail_failure({"code": "S302"})
    said = log_of(tmp_path) + capsys.readouterr().out
    assert "送れませんでした" in said and shown in said
    assert not any(w in said for w in (SENDER, TO_ADMIN, SECRET_WORD, "abcd"))


def test_T_R32_without_word_or_setting(gmail, values, monkeypatch, tmp_path):
    notice_mail.mail_failure({"code": "S302"})
    assert "登録されていません" in log_of(tmp_path) and not Server.made

    def broken():
        raise ToolError("S101", f"形が違う値 {TO_USER}")

    monkeypatch.setattr(notice_mail, "load", broken)
    notice_mail.mail_failure({"code": "S101"})
    last = notice_mail.last_result(tmp_path / "logs")
    assert "設定の値が範囲の外" in last and TO_USER not in last


def test_T_R33_window_is_shown_once_for_one_to_four(monkeypatch, tmp_path):
    shown = []
    monkeypatch.setattr(errors, "popup", shown.append)
    monkeypatch.setattr(new_meeting.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1))
    monkeypatch.setattr(new_meeting, "status_of", lambda *a: None)
    with pytest.raises(ToolError) as e:
        errors.step_main(lambda: new_meeting.run_all(tmp_path / "a.m4a", "sonnet"))
    assert e.value.told and not shown
    with pytest.raises(ToolError):  # ほかのエラーは、今までどおり知らせる
        errors.step_main(lambda: (_ for _ in ()).throw(ToolError("S103")))
    assert [x.error_code for x in shown] == ["S103"]
