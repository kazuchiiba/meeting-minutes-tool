/-
  決定台帳の採点役
  更新の前と後の台帳を見て、約束（要件定義書の表 M-7）が守られているかを判定する。
  判定関数 check は、約束を書いた命題 Promises から自動で作るため、
  「判定が約束と一致する」ことが定理 check_correct として成り立つ。
-/
import Lean.Data.Json
open Lean

namespace LedgerJudge

inductive Status where
  | active | superseded | pending | done | withdrawn
  deriving DecidableEq, Repr

structure Row where
  id : Nat
  kind : String
  content : String
  date : String
  status : Status
  sup : Option Nat
  deriving DecidableEq, Repr

/-! 約束。名前と P の番号は、要件定義書の表 M-7 と対応する（REQ-M81。`tests/test_promise_table.py` が確かめる）。
    前後の台帳の行は、番号で対応づける。 -/

/-- 番号 i の行。全部の組を比べずに済むように、先に番号で絞る -/
abbrev rowsAt (rows : List Row) (i : Nat) : List Row := rows.filter (·.id == i)

/-- P6 行は台帳から消えない（REQ-M15・M24） -/
abbrev RowsKept (before after : List Row) : Prop :=
  ∀ r ∈ before, rowsAt after r.id ≠ []

/-- P11 行の中身（種類・内容・決めた日）は変わらない（REQ-M15・M24） -/
abbrev ContentKept (before after : List Row) : Prop :=
  ∀ r ∈ before, ∀ r' ∈ rowsAt after r.id,
    r'.kind = r.kind ∧ r'.content = r.content ∧ r'.date = r.date

/-- P9 人の確定がなければ、状態も置き換え先も変わらない（REQ-M16） -/
abbrev UnconfirmedKeepsStatus (before after : List Row) (confirmed : Bool) : Prop :=
  confirmed = false → ∀ r ∈ before, ∀ r' ∈ rowsAt after r.id,
    r'.status = r.status ∧ r'.sup = r.sup

/-- P5 置き換え済みは戻らず、置き換えた先の番号も変わらない（REQ-M15・M24） -/
abbrev SupersededFinal (before after : List Row) : Prop :=
  ∀ r ∈ before, r.status = .superseded → ∀ r' ∈ rowsAt after r.id,
    r'.status = .superseded ∧ r'.sup = r.sup

/-- P12 置き換えられるのは有効か保留の行で、置き換え先はその時に有効な行（REQ-M19・M20・M24） -/
abbrev OpenReplacedByActive (before after : List Row) : Prop :=
  ∀ r ∈ before, r.status ≠ .superseded → ∀ r' ∈ rowsAt after r.id, r'.status = .superseded →
    (r.status = .active ∨ r.status = .pending) ∧
    ∃ q ∈ after, r'.sup = some q.id ∧ q.status = .active

/-- P2 置き換え済みの行にだけ置き換え先があり、置き換え先は台帳の行（REQ-M15） -/
abbrev SupersededLinked (after : List Row) : Prop :=
  ∀ r ∈ after, (r.status = .superseded ↔ r.sup ≠ none) ∧
    (r.sup ≠ none → ∃ q ∈ after, r.sup = some q.id)

/-- 番号 i の行から置き換えをたどり、n 行以内に置き換え済みでない行に着くか -/
def endsWithin (rows : List Row) : Nat → Nat → Bool
  | 0, _ => false
  | n + 1, i => match rows.find? (·.id == i) with
    | some r => r.status != .superseded || r.sup.any (endsWithin rows n)
    | none => false

/-- P1・P3 置き換えはぐるぐる回らず、たどると置き換え済みでない行に着く（REQ-M15・M24）。
    輪がなければ、台帳の行の数までたどれば必ず着く -/
abbrev ChainEnds (after : List Row) : Prop :=
  ∀ r ∈ after, endsWithin after after.length r.id = true

/-- P4 置き換え先は、同じ日か後に決まった、同じ種類の行（REQ-M24）。決めた日は YYYY-MM-DD なので、文字の順で比べる -/
abbrev ForwardSameKind (after : List Row) : Prop :=
  ∀ r ∈ after, ∀ q ∈ after, r.sup = some q.id → q.kind = r.kind ∧ ¬ q.date < r.date

/-- P7 決定事項は完了にならない（REQ-M14・M24） -/
abbrev DecisionNotDone (after : List Row) : Prop :=
  ∀ r ∈ after, r.kind = "決定事項" → r.status ≠ .done

/-- 台帳の約束の全部 -/
abbrev Promises (before after : List Row) (confirmed : Bool) : Prop :=
  RowsKept before after ∧ ContentKept before after ∧ UnconfirmedKeepsStatus before after confirmed ∧
  SupersededFinal before after ∧ OpenReplacedByActive before after ∧
  SupersededLinked after ∧ ChainEnds after ∧ ForwardSameKind after ∧ DecisionNotDone after

-- 約束をまとめて「判定できる」と示すのに、既定（128）の大きさでは足りない
set_option synthInstance.maxSize 512 in
/-- 採点役 -/
def check (before after : List Row) (confirmed : Bool) : Bool :=
  decide (Promises before after confirmed)

/-- 採点役の判定は、約束とちょうど一致する -/
theorem check_correct (b a : List Row) (c : Bool) :
    check b a c = true ↔ Promises b a c := by
  simp [check]

/-! 具体例での確認（約束を破る更新は不合格になる） -/
def r1 : Row := ⟨1, "決定事項", "A案で進める", "2026-12-01", .active, none⟩
def r2 : Row := ⟨2, "決定事項", "B案で進める", "2026-12-10", .active, none⟩

example : check [r1, r2] [{ r1 with status := .superseded, sup := some 2 }, r2] true = true := by decide
example : check [r1, r2] [{ r1 with status := .superseded, sup := some 2 }, r2] false = false := by decide
example : check [r1, r2] [r2] true = false := by decide
example : check [r1] [{ r1 with content := "C案" }] true = false := by decide
example : check [r1] [{ r1 with status := .superseded }] true = false := by decide

/-! JSON の読み込み（1行に1件） -/
instance : FromJson Status where
  fromJson? j := do
    match (← j.getStr?) with
    | "有効" => pure .active
    | "置き換え済み" => pure .superseded
    | "保留" => pure .pending
    | "完了" => pure .done
    | "取り下げ" => pure .withdrawn
    | s => throw s!"unknown status {s}"

instance : FromJson Row where
  fromJson? j := do
    pure ⟨← j.getObjValAs? Nat "id", ← j.getObjValAs? String "kind",
          ← j.getObjValAs? String "content", ← j.getObjValAs? String "date",
          ← j.getObjValAs? Status "status",
          ← j.getObjValAs? (Option Nat) "superseded_by"⟩

def judgeLine (line : String) : String :=
  match (do
      let j ← Json.parse line
      let b ← j.getObjValAs? (List Row) "before"
      let a ← j.getObjValAs? (List Row) "after"
      let c ← j.getObjValAs? Bool "confirmed"
      pure (check b a c) : Except String Bool) with
  | .ok true => "1"
  | .ok false => "0"
  | .error e => s!"E {e}"

end LedgerJudge

partial def loop (h : IO.FS.Stream) : IO Unit := do
  let line ← h.getLine
  if line.isEmpty then return
  let t := line.trimAscii.toString
  if !t.isEmpty then
    IO.println (LedgerJudge.judgeLine t)
    (← IO.getStdout).flush
  loop h

def main : IO Unit := do loop (← IO.getStdin)
