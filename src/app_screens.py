"""統合アプリケーションの画面の一覧（GitHub Issue #71、要件 REQ-U03〜U05、要件定義書の表 U-1）。

メニューはこの表から作る。画面を足す・名前を変える・並べ替える・別の機能群に移すときは、この表の行を直すだけでよい。
画面ができているかどうかは、app.py の PAGES に中身を作る関数があるかで決まる（ここには書かない）。
"""

USER, ADMIN = "user", "admin"
ROLES = {USER: "ユーザー", ADMIN: "システム管理者"}

COMMON = "共通"
MAKE = "議事録を作る"
EXTRACT = "正しい情報を取り出す"
MAINTAIN = "維持管理する"

# 1行に1画面：ID・名前・役割・機能群・関係する Issue・説明。メニューはこの順に並ぶ。
SCREENS = (
    {"id": "home", "名前": "ホーム", "役割": USER, "機能群": COMMON, "Issue": "#71",
     "説明": "保管されている会議の一覧と、それぞれの状態を見る。"},
    {"id": "user_notice", "名前": "ユーザーの通知先", "役割": USER, "機能群": COMMON, "Issue": "#71・#73・#96",
     "説明": "ユーザーあてのエラーの通知と、処理が終わった知らせを送るメールの宛先を登録する。"},
    {"id": "audio_range", "名前": "録音の範囲の編集", "役割": USER, "機能群": MAKE, "Issue": "#71",
     "説明": "録音を置き、波形を見て聞きながら、会議の開始・終了の位置、処理しない区間、1本に複数の会議があるときの区切りを決める。"},
    {"id": "new_meeting", "名前": "新しい会議", "役割": USER, "機能群": MAKE, "Issue": "#71・#73",
     "説明": "録音やテキストを置き、会議情報を入れて、処理を始める（PC に余裕がなければ順番待ちの列に入る）。"},
    {"id": "status", "名前": "録音ステータス確認", "役割": USER, "機能群": MAKE, "Issue": "#71・#73",
     "説明": "複数の録音の状態（順番待ち・処理中の工程・確認待ち・終わり）と、完了予定時刻を一覧で見る。"},
    {"id": "minutes", "名前": "議事録の確認", "役割": USER, "機能群": MAKE, "Issue": "#71・#45・#98",
     "説明": "会議情報と議事録を見て直す。打った文は自動で下書きに残り、前の版に戻せる。行を選ぶと根拠の発言の音声を聞ける。話者の候補を確定する。Word に出して直せる。"},
    {"id": "bodies", "名前": "会議体と保管", "役割": USER, "機能群": EXTRACT, "Issue": "#71・#4・#35",
     "説明": "会議体ごとの会議の一覧と定義。会議体の候補を確定する。フォルダの作成と名前の変更。"},
    {"id": "decisions", "名前": "決定・課題・TODO", "役割": USER, "機能群": EXTRACT, "Issue": "#71・#5・#29",
     "説明": "今、正しい決定事項・課題・TODO と、その経緯を見て直す。食い違いの候補を確定する。Excel などに出力する。"},
    {"id": "glossary", "名前": "用語集", "役割": USER, "機能群": MAINTAIN, "Issue": "#71・#34",
     "説明": "用語・人名の一覧を見ながら、足す・直す・消す（論理削除）。追加の候補を確定する。"},
    {"id": "people", "名前": "人と声の台帳", "役割": USER, "機能群": MAINTAIN, "Issue": "#71・#33",
     "説明": "人と声の一覧を見ながら、足す・直す・消す（論理削除）。所属・役割は任意で登録する。"},
    {"id": "settings", "名前": "設定", "役割": ADMIN, "機能群": MAINTAIN, "Issue": "#71・#37・#48",
     "説明": "設定の Excel の中身を画面で変える。範囲の外の値は入れられない。"},
    {"id": "records", "名前": "処理の記録と精度", "役割": ADMIN, "機能群": MAINTAIN, "Issue": "#71・#21",
     "説明": "会議をまたいで、精度と処理時間の記録を見る。設定を変える前と後を比べる。"},
    {"id": "admin_notice", "名前": "管理者の通知先", "役割": ADMIN, "機能群": MAINTAIN, "Issue": "#71・#73・#96",
     "説明": "システム管理者あてのエラーの通知を送るメールの宛先を登録する。"},
    {"id": "templates", "名前": "議事録のテンプレート", "役割": ADMIN, "機能群": MAINTAIN, "Issue": "#71・#100",
     "説明": "会社や会議体ごとに違う議事録の Word のテンプレートを登録・差し替えし、会議体ごとに選ぶ。中身は手元だけに置き、GitHub には上げない。"},
)


def screens_of(role: str, screens=SCREENS) -> list[dict]:
    return [s for s in screens if s["役割"] == role]


def menu(role: str, screens=SCREENS) -> list[tuple[str, list[dict]]]:
    """その役割の画面を、機能群ごとにまとめる。機能群は表の中で最初に出てきた順に並ぶ。"""
    groups: dict[str, list[dict]] = {}
    for s in screens_of(role, screens):
        groups.setdefault(s["機能群"], []).append(s)
    return list(groups.items())


def find(role: str, screen_id: str, screens=SCREENS) -> dict:
    """その役割の画面を ID で探す。ないとき・役割が違うときは、その役割の最初の画面を返す。"""
    own = screens_of(role, screens)
    return next((s for s in own if s["id"] == screen_id), own[0])
