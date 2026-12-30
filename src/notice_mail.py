"""お知らせのメール（GitHub Issue #96。要件定義書 9章 REQ-R21・R23・R24、仕様書「処理の再開とエラーコード」）。

- 処理がエラーで止まったときと終わったときに、登録した宛先へ知らせる。会議の中身・録音の名前・人の名前は入れない。
- 送れなくても処理は止めず、結果を logs/notice_mail.log に残す。
- 送り方を足すときは、SENDERS に関数を足し、setting.py の CHOICES["mail_sender"] に同じ名前を足す。
"""

import os
import smtplib
from email.message import EmailMessage
from pathlib import Path

from errors import CODES, NO_POPUP, PEOPLE, ToolError
from paths import LOGS
from run_status import now
from setting import SEND, choice, load, mails, number, secret

MAIL_LOG = "notice_mail.log"
GMAIL_SERVER = "smtp.gmail.com"  # Gmail の送信用サーバー。465 番は、つなぐときから暗号化する
GMAIL_KEYS = ("GMAIL_ADDRESS", "GMAIL_APP_PASSWORD")  # .env か環境変数に置く、送る側のアドレスと合言葉
ADDRESS_OF = {"U": "notify_user_mail", "S": "notify_admin_mail"}  # 直す人 → 宛先の項目
TOOL = "議事録作成ツール"
WHERE = "どの録音かは、PC の画面の「録音ステータス確認」で見てください（このメールには会議の情報を入れていません）。"


def gmail_ready() -> bool:
    return all(secret(k) for k in GMAIL_KEYS)


def send_gmail(message: EmailMessage, timeout: float) -> None:
    address, password = (secret(k) for k in GMAIL_KEYS)
    if not address or not password:
        raise ToolError("S501", f"送る側の Gmail が登録されていません（.env に {' と '.join(GMAIL_KEYS)} を書く）")
    message["From"] = address
    try:
        # local_hostname：決めないと、この PC の名前が相手に伝わる
        with smtplib.SMTP_SSL(GMAIL_SERVER, smtplib.SMTP_SSL_PORT, local_hostname="localhost", timeout=timeout) as server:
            server.login(address, "".join(password.split()))  # Google の画面では4文字ごとに空白が入る
            refused = server.send_message(message)
    except smtplib.SMTPAuthenticationError as e:
        raise ToolError("S501", "Gmail に入れませんでした。送る側のアドレスと、アプリ パスワードを確かめてください") from e
    except smtplib.SMTPRecipientsRefused as e:
        raise ToolError("S501", "宛先が受け付けられませんでした。メールアドレスを確かめてください") from e
    except UnicodeError as e:
        raise ToolError("S501", "送る側のアドレスかアプリ パスワードに、使えない文字があります。.env を確かめてください") from e
    except (smtplib.SMTPException, OSError) as e:
        raise ToolError("S501", f"Gmail につなげないか、送っている途中で切れました（{type(e).__name__}）。ネットワークを確かめてください") from e
    if refused:
        raise ToolError("S501", f"{len(refused)}件の宛先が受け付けられませんでした。メールアドレスを確かめてください")


SENDERS = {"Gmail": send_gmail}  # 設定の mail_sender の値 → 送る関数


def send(key: str, title: str, lines: list[str], values: dict) -> bool:
    """宛先の項目 key に登録した人へ送る。宛先がない・送らない設定なら、何もせず False。"""
    to, sender = mails(key, values), choice("mail_sender", values)
    if not to or sender not in SENDERS:
        return False
    message = EmailMessage()
    message["To"], message["Subject"] = ", ".join(to), f"{TOOL}：{title}"
    message.set_content("\n".join([*lines, "", f"時刻：{now()}"]))
    SENDERS[sender](message, number("mail_timeout_sec", values))
    return True


def write_log(line: str, logs: Path) -> None:
    logs.mkdir(parents=True, exist_ok=True)
    with (logs / MAIL_LOG).open("a", encoding="utf-8") as f:
        f.write(f"{now()}\t{line}\n")


def last_result(logs: Path | None = None) -> str:
    """最後に送ろうとした結果の1行（まだなければ空）。"""
    try:
        return (logs or LOGS).joinpath(MAIL_LOG).read_text(encoding="utf-8").splitlines()[-1].replace("\t", "　")
    except (OSError, IndexError):
        return ""


def attempt(key: str, title: str, lines: list[str], on: str = "") -> None:
    """処理の中から送る。送れなくても例外を出さず、結果を残す。on は、送るかどうかを選ぶ設定の項目。"""
    if os.environ.get(NO_POPUP):
        return
    try:
        values = load()
        if on and choice(on, values) != SEND:
            return
        if not send(key, title, lines, values):
            return
        result = "送りました"
    except (Exception, ToolError) as e:  # noqa: BLE001  何が起きても、知らせのために処理を止めない
        code = e.error_code if isinstance(e, ToolError) else ""  # S501 のほかの文は、設定に書いた宛先を含むことがある
        result = f"送れませんでした：{e.message if code == 'S501' else CODES[code][0] if code else type(e).__name__}"
    print(f"お知らせのメール（{title}）：{result}", flush=True)
    try:
        write_log(f"{title}\t{result}", LOGS)
    except OSError:
        pass


def mail_failure(error: dict) -> None:
    """処理が止まったことを、直す人に知らせる。直す人のいないコード（A・R）は送らない。中身は、コードから決まる文だけにする。"""
    code = error["code"]
    if code[0] in PEOPLE:
        _, guide, restart = CODES[code]
        attempt(ADDRESS_OF[code[0]], f"処理が止まりました（{code}）",
                [f"処理が止まりました。{guide}。", "", f"エラーコード：{code}", f"対応する人：{PEOPLE[code[0]]}", f"再開のしかた：{restart}", WHERE])


def mail_done(until: str) -> None:
    """処理が終わったことを、ユーザーに知らせる。until は、どこまで終わったか。"""
    attempt("notify_user_mail", "処理が終わりました", [f"{until}が終わりました。", "", WHERE], on="mail_on_done")


def send_test(key: str, values: dict, logs: Path) -> str:
    """通知先の画面のテスト送信。送れなければ、理由を付けて止まる。"""
    if choice("mail_sender", values) not in SENDERS:
        raise ToolError("S501", "設定の「通知メールの送り方」が「送らない」です")
    if not send(key, "テスト送信", ["通知先の画面から送った、テストのメールです。このメールが届けば、設定はできています。"], values):
        raise ToolError("S501", "宛先がありません。先に宛先を保存してください")
    write_log("テスト送信\t送りました", logs)
    return "テストのメールを送りました。届いたか確かめてください（迷惑メールに入ることがあります）。"
