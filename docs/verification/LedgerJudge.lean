/-
  決定台帳の採点役
  更新の前と後の台帳を見て、約束 P1〜P4 が守られているかを判定する。
  判定関数 check は、約束を書いた命題 Promises から自動で作るため、
  「判定が約束と一致する」ことが定理 check_correct として成り立つ。
-/
import Lean
open Lean

namespace LedgerJudge

inductive Status where
  | active | superseded | pending
  deriving DecidableEq, Repr

structure Row where
  id : Nat
  kind : String
  content : String
  date : String
  status : Status
  sup : Option Nat
  deriving DecidableEq, Repr

/-- 置き換え済みの行が、台帳にある別の行とつながっている -/
def Linked (after : List Row) (r : Row) : Prop :=
  match r.sup with
  | some t => t ≠ r.id ∧ ∃ q ∈ after, q.id = t
  | none => False

instance (after : List Row) (r : Row) : Decidable (Linked after r) := by
  unfold Linked; split <;> infer_instance

/-- 台帳の約束。P1・P2：前の台帳のどの行も、後の台帳に同じ番号・同じ中身で残る。P4：人の確定がなければ、その行の状態とつながり先も変わらない。P3：後の台帳の「置き換え済み」の行は、必ず別の行とつながる -/
def Promises (before after : List Row) (confirmed : Bool) : Prop :=
  (∀ r ∈ before, ∃ r' ∈ after,
      r'.id = r.id ∧ r'.kind = r.kind ∧ r'.content = r.content ∧ r'.date = r.date ∧
      (confirmed = false → r'.status = r.status ∧ r'.sup = r.sup)) ∧
  (∀ r ∈ after, r.status = .superseded → Linked after r)

instance (b a : List Row) (c : Bool) : Decidable (Promises b a c) := by
  unfold Promises; infer_instance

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
    | s => throw s!"unknown status {s}"

instance : FromJson Row where
  fromJson? j := do
    let sup : Option Nat := (j.getObjValAs? Nat "superseded_by").toOption
    pure ⟨← j.getObjValAs? Nat "id", ← j.getObjValAs? String "kind",
          ← j.getObjValAs? String "content", ← j.getObjValAs? String "date",
          ← j.getObjValAs? Status "status", sup⟩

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
