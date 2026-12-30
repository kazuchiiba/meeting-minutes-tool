"""エラーコードの一覧と、エラーの止め方（GitHub Issue #73。要件定義書 9章、仕様書「処理の再開とエラーコード」）。

- エラーで止めるときは `raise ToolError("U202", "何が起きたか・どうすればよいか")`。表示の後ろに（U202）が付く。
- 一括実行（run_pipeline.py）から動く工程は `step_main(main)` で始める。止まった理由を一括実行に伝える。
どの環境（.venv・.venv-diar・.venv-diar4）でも動くように、標準のライブラリだけを使う。
"""

import codecs
import errno
import os
import subprocess
import sys
from pathlib import Path

from run_status import now, process_id, write_json

# コード → (内容, コードだけで決まるときに表示する文, 再開のしかた)。要件定義書の表 R-2 と同じにする（T-R11）
AS_IS, FIX, FIX_RESTART, BACK = "そのまま再開", "直してから再開", "直してから最初から", "前の工程からやり直し"
CODES = {
    "U101": ("入力の音声・テキストが見つからない", "指定したファイルが見つかりません。置き場所と名前を確かめてください", FIX),
    "U102": ("音声を読めない（形式が違う・壊れている）", "この録音は読めません。別の形式で書き出し直してください", FIX_RESTART),
    "U103": ("テキスト（Teams・Notion など）の形式を読めない", "このテキストの形式は読めません。対応している形式で出し直してください", FIX_RESTART),
    "U201": ("会議情報ファイルがない", "会議情報がありません。会議名・参加者などを入力してください", FIX),
    "U202": ("会議の開始・終了の位置の書き方が違う", "会議の開始位置・終了位置は 4:40 や 1:02:30 の形で書いてください", FIX),
    "U203": ("終了の位置が開始より前、または録音の長さを超える", "会議の終了位置が、開始位置より前か、録音より長くなっています。直してください", FIX),
    "U204": ("「話者分離」「用語集を渡す」の欄の値が違う", "会議情報ファイルの欄の値が正しくありません。選べる値で書いてください", FIX),
    "U205": ("会議の種類が読めない", "会議の種類が読めません。A〜G から選んでください", FIX),
    "U301": ("確認していない議事録を保管しようとした", "確認が済んだ議事録だけを保管します。確認してから保管してください", FIX),
    "U302": ("会議の日付が分からない・書き方が違う", "会議の日付を 20260105 の形で入れてください", FIX),
    "U303": ("会議体がない・同じ名前の会議がある・使えない文字がある", "会議体か会議の名前を確かめてください", FIX),
    "U304": ("声の確認で、選んでいない音声や名前のない人が残っている", "まだ選んでいない音声があります。選んでから確定してください", FIX),
    "U305": ("Excel を開いたままで作り直せない", "Excel を閉じてから、もう一度実行してください", FIX),
    "U306": ("台帳（用語集・人と声の台帳）の入力が足りない・違う・重なる", "入れた値を確かめてください。同じものがすでにあれば、そちらを直してください", FIX),
    "U307": ("議事録のテンプレートに、必要な表・見出しなどがない", "この Word は議事録のテンプレートに使えません。足りないものを直してから、登録し直してください", FIX),
    "S101": ("設定の値が範囲の外・選べる値以外・空", "設定の値が正しくありません。管理者に連絡してください", FIX),
    "S102": ("話者分離のモデルの一覧に不備がある", "話者分離のモデルの設定に不備があります。管理者に連絡してください", FIX),
    "S103": ("文字起こし・議事録のモデルが一覧にない、または使えない設定", "モデルが使えない設定になっています。管理者に連絡してください", FIX),
    "S201": ("話者分離・声の照合の実行環境がない", "話者分離の環境が作られていません。管理者に連絡してください", FIX),
    "S202": ("モデルの利用の許可（トークン）がない・切れている", "モデルを使う許可がありません。管理者に連絡してください", FIX),
    "S203": ("モデルを取ってこられない（ダウンロードの失敗）", "モデルを取ってこられませんでした。ネットワークを確かめてください", FIX),
    "S301": ("メモリが足りず、処理が止まった", "メモリが足りずに止まりました。ほかの重い処理が終わってから、続きから再開してください", AS_IS),
    "S302": ("ディスクの空きが足りない", "保存先の空きが足りません。空きを作るか、管理者に連絡してください", FIX),
    "S401": ("保管場所がクラウドと同期中で、移せない", "保管場所の同期を止めてから、もう一度実行してください", FIX),
    "S501": ("お知らせのメールを送れない", "お知らせのメールを送れませんでした。通知先の画面で送り方を確かめてください", FIX),
    "A101": ("工程が想定していない理由で失敗した", "想定外の理由で止まりました。記録を AI に渡して調べます", FIX),
    "A102": ("前の工程の出力がない・壊れている", "前の工程の結果が読めません。前の工程からやり直してください", BACK),
    "A201": ("移したあとのファイルの数が合わない", "移したファイルの数が合いません。記録を AI に渡して調べます", FIX),
    "A202": ("工程の結果どうしが合わない", "前の工程の結果が、録音と合いません。前の工程からやり直してください", BACK),
    "R101": ("PC の停止・再起動・電源断などで、処理が途中で止まった", "処理が途中で止まりました。続きから再開できます", AS_IS),
    "R102": ("記録者が処理を止めた", "記録者が止めました。続きから再開できます", AS_IS),
    "R103": ("同じ録音の処理がまだ動いている", "この録音は今も処理中です。終わるまで待ってください", AS_IS),
}
STEP_FILE = "MINUTES_STEP_FILE"  # 一括実行が工程に渡す環境変数。工程が、動いていることと止まった理由を書くファイル


NO_POPUP = "MINUTES_NO_POPUP"  # お知らせの窓もメールも出さない環境変数（自動テスト用）
PEOPLE = {"U": "ユーザー", "S": "システム管理者"}  # 直す人。A は AI、R は自動で再開するので、知らせる人はいない（REQ-R19）


def failure(code: str, message: str) -> dict:
    """記録に残すエラー。直す人がいれば、知らせる相手（notify）も残す。"""
    return {"code": code, "message": message} | ({"notify": PEOPLE[code[0]]} if code[0] in PEOPLE else {})


class ToolError(SystemExit):
    """コード付きのエラー。受け取らなければ「文（コード）」を表示して、終了コード 1 で止まる。"""

    def __init__(self, code: str, message: str | None = None, told: bool = False):
        """told：もう窓で知らせたエラーを、呼んだ側が止まるために投げ直すとき。"""
        self.error_code, self.message, self.told = code, message or CODES[code][1], told
        super().__init__(f"{self.message}（{code}）")


NO_MEMORY = ("not enough memory", "bad allocation", "bad_alloc", "failed to allocate", "unable to allocate", "cannot allocate memory")
NO_MEMORY_WINERROR, DISK_FULL_WINERROR = (8, 1455), (39, 112)  # Windows が決めたエラー番号
NO_ACCESS = ("GatedRepoError", "LocalTokenNotFoundError")
NO_NETWORK = ("LocalEntryNotFoundError", "OfflineModeIsEnabled", "ConnectionError", "ConnectError", "ConnectTimeout", "ReadTimeout",
              "MaxRetryError", "ProxyError", "SSLError")


def code_of(error: BaseException) -> str:
    """例外から、分かる範囲でコードを決める。分からなければ A101。"""
    seen = []
    while error and error not in seen:  # 元の原因までたどる
        seen.append(error)
        error = error.__cause__ or error.__context__
    for e in seen:
        names, text = {c.__name__ for c in type(e).__mro__}, str(e).lower()
        winerror, number = getattr(e, "winerror", None), getattr(e, "errno", None)
        status = getattr(getattr(e, "response", None), "status_code", None)
        if isinstance(e, ToolError):
            return e.error_code
        if isinstance(e, KeyboardInterrupt):
            return "R102"
        if isinstance(e, MemoryError) or number == errno.ENOMEM or winerror in NO_MEMORY_WINERROR or any(w in text for w in NO_MEMORY):
            return "S301"
        if number == errno.ENOSPC or winerror in DISK_FULL_WINERROR:
            return "S302"
        if names & set(NO_ACCESS) or status in (401, 403):
            return "S202"
        if "invalid model size" in text:  # faster-whisper のモデル名の誤り
            return "S103"
        if names & set(NO_NETWORK):
            return "S203"
    return "A101"


def as_tool_error(error: BaseException) -> ToolError:
    return error if isinstance(error, ToolError) else ToolError(code_of(error))


# Windows が決めた終了コード：メモリ不足（NO_MEMORY・COMMITMENT_LIMIT・PAGEFILE_QUOTA）と、Ctrl+C
EXIT_NO_MEMORY = (0xC0000017, 0xC000012D, 0xC0000007)
EXIT_CTRL_C = 0xC000013A


def code_of_exit(returncode: int) -> str:
    """理由を伝えずに止まった工程の、終了コードからコードを決める。見分けられなければ A101。"""
    value = returncode & 0xFFFFFFFF
    return "S301" if value in EXIT_NO_MEMORY else "R102" if value == EXIT_CTRL_C else "A101"


def wants_popup() -> bool:
    if os.environ.get(NO_POPUP) or os.name != "nt":
        return False
    try:
        from setting import choice  # 設定を読めない環境（.venv-diar など）と、設定の誤りを知らせるときは、出す

        return choice("error_popup") == "出す"
    except (ImportError, ToolError, OSError, ValueError):
        return True


def popup(error: ToolError) -> None:
    """ユーザー・システム管理者が直すエラーを、窓で知らせる（REQ-R20）。閉じるのを待たないよう、別のプログラムとして出す。"""
    code = error.error_code
    if code[0] not in PEOPLE or not wants_popup():
        return
    text = f"{error.message}\n\nエラーコード：{code}\n対応する人：{PEOPLE[code[0]]}\n再開のしかた：{CODES[code][2]}"
    try:
        subprocess.Popen([sys.executable, __file__, f"議事録作成ツール（{code}）", text], creationflags=subprocess.CREATE_NO_WINDOW,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        print(f"お知らせの窓を出せませんでした：{e}", file=sys.stderr)


def show_window(title: str, text: str) -> None:
    import ctypes

    ctypes.windll.user32.MessageBoxW(None, text, title, 0x30 | 0x10000 | 0x40000)  # 注意の印・前面に出す・手前に固定


def report(name: str | None, note: dict) -> None:
    """一括実行に伝えるファイルを書く。書けなくても、処理は止めない。"""
    if not name:
        return
    try:
        write_json(Path(name), note)
    except OSError as e:
        print(f"処理の状態を書けませんでした（処理は続けます）：{e}", file=sys.stderr)


def utf8_stdio() -> None:
    """画面の出力とエラーの出力を UTF-8 にする。ファイルに残したとき、出力先の設定（Shift-JIS など）にかかわらず
    1つの文字コードにそろえる（REQ-Y07）。既に UTF-8 なら触らない（pytest の出力の受け取りを乱さない。ISSUE-060）。"""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and codecs.lookup(stream.encoding).name != "utf-8":
            stream.reconfigure(encoding="utf-8")


def step_main(main) -> None:
    """プログラムの入り口。一括実行から動く工程なら、動いていることと止まった理由を、渡されたファイルに書く。

    単独で動かしたときは、人が直すエラーを窓で知らせる（一括実行の中では、一括実行が知らせる）。
    """
    utf8_stdio()
    name = os.environ.get(STEP_FILE)
    note = {"process": process_id()}
    report(name, note)
    try:
        main()
        report(name, {**note, "end": now()})  # 一括実行だけが先に止まっていても、終わったと分かるように残す
    except BaseException as e:
        if isinstance(e, SystemExit) and not isinstance(e, ToolError):
            raise  # 使い方の表示など
        error = as_tool_error(e)
        code = error.error_code
        report(name, {**note, "end": now(), **failure(code, error.message), "detail": f"{type(e).__name__}: {e}"})
        if not name and not error.told:
            popup(error)
        if error is e or code == "A101":  # 想定外のときは、調べるための詳しい表示を残す
            raise
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        raise error from None


if __name__ == "__main__":
    show_window(*sys.argv[1:])
