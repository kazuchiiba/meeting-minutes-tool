-- 決定台帳の約束のモデル（要件定義書 2.2・2.9、REQ-M13〜M16・M18〜M20・M24〜M26。GitHub Issue #29・#76）
-- 要件に書いてあることだけを決まりにする（REQ-M26）。要件を変えたら、このモデルも直す。
-- check は「反例なし」、run は「例あり」が合格。tools/run_alloy.py で全部を実行する（REQ-M27）。
open util/ordering[Day]

sig Day {}
sig Meeting { held: one Day }
sig Tag {}
sig Person {}

-- 種類（REQ-M13）
abstract sig Kind {}
one sig Decision, Todo, OpenIssue extends Kind {}

-- 状態（REQ-M14）
abstract sig Status {}
one sig Active, Replaced, Pending, Done, Withdrawn extends Status {}

-- 1行（REQ-M13）。種類・内容・決めた日・出典は書き換えない（REQ-M15）ので var にしない
sig Row {
  kind: one Kind,
  decidedOn: one Day,
  source: one Meeting,
  tags: set Tag,
  owner: lone Person,
  due: lone Day,
  var status: one Status,
  var replacedBy: lone Row,
  var rejected: set Row     -- 候補への判断で「違う」とした相手（REQ-M20）
} {
  decidedOn = source.held
  kind = Todo implies (one owner and one due)
  kind != Todo implies (no owner and no due)
}

-- 台帳に載っている行（行は消さない：REQ-M15）
var sig Ledger in Row {}

-- 食い違いの候補（備考に「食い違いの候補あり（相手の番号）」と書かれる組。REQ-M19）
-- newer が新しい決定（正の候補：REQ-M18）、older が置き換えられる側
var sig Candidate { var newer: one Row, var older: one Row }

fact init {
  no Ledger
  no Candidate
}

fun open_: set Status { Active + Pending }        -- 候補を出してよい状態（ほかは候補を出さない）

------------------------------------------------------------------ 枠（変えないもの）
pred keepRows[rs: set Row] {
  all x: rs | x.status' = x.status and x.replacedBy' = x.replacedBy and x.rejected' = x.rejected
}
pred keepCandidates[cs: set Candidate] {
  all c: cs | c.newer' = c.newer and c.older' = c.older
}

------------------------------------------------------------------ 操作
-- AI：議事録から新しい行を書き出す（REQ-M11）。新しい行は「有効」
pred aiAddRow[r: Row] {
  r not in Ledger
  Ledger' = Ledger + r
  r.status' = Active and no r.replacedBy' and no r.rejected'
  keepRows[Ledger]
  Candidate' = Candidate and keepCandidates[Candidate]
}

-- AI：食い違いの候補を出す（REQ-M16・M18・M19）。状態は変えない
pred aiPropose[n, o: Row] {
  n + o in Ledger
  n != o
  n.kind = o.kind                          -- 同じ種類どうし（REQ-M19） rule:same_kind
  n.status + o.status in open_             -- 有効か保留の行どうし（REQ-M19）
  o.decidedOn in n.decidedOn.prevs + n.decidedOn  -- 新しいほう（同じ日も可）を正の候補に（REQ-M18・M24）
  n not in o.rejected and o not in n.rejected  -- 「違う」とした組は出さない（REQ-M20）
  no c: Candidate | c.newer + c.older = n + o   -- 同じ組（向きは問わない）の候補は1つだけ
  one Candidate' - Candidate
  all c: Candidate' - Candidate | c.newer' = n and c.older' = o
  Candidate in Candidate' and keepCandidates[Candidate]
  Ledger' = Ledger
  keepRows[Row]
}

-- 人：候補を「確定する」（REQ-M15・M20）。置き換え先の番号はツールが入れる
pred humanConfirm[c: Candidate] {
  c in Candidate
  c.older.status in open_
  c.newer.status = Active                  -- 置き換え先は有効な行（REQ-M24）
  c.older.status' = Replaced
  c.older.replacedBy' = c.newer
  c.older.rejected' = c.older.rejected
  keepRows[Row - c.older]
  Ledger' = Ledger
  -- 置き換え済みになった行の候補は消す（REQ-M19）
  Candidate' = Candidate - { d: Candidate | c.older in d.newer + d.older }
  keepCandidates[Candidate']
}

-- 人：候補を「違う」とする（REQ-M20）。備考の候補を消し、同じ組をもう出さない
pred humanReject[c: Candidate] {
  c in Candidate
  c.older.rejected' = c.older.rejected + c.newer
  c.older.status' = c.older.status and c.older.replacedBy' = c.older.replacedBy
  keepRows[Row - c.older]
  Ledger' = Ledger
  Candidate' = Candidate - c
  keepCandidates[Candidate']
}

-- 人：状態を選ぶ（REQ-M14・M20・M24）。ツールが受け付ける変更だけを書く
-- 受け付けない変更（置き換え済みを戻す、決定事項を完了にするなど）は反映されない＝状態は変わらない
pred humanSetStatus[r: Row, s: Status] {
  r in Ledger
  r.status != Replaced                     -- 置き換え済みは戻さない。完了・取り下げは戻せる rule:replaced_final
  s != r.status
  s in Active + Pending + Done + Withdrawn -- 置き換え済みは「確定する」でだけ付く
  s = Done implies r.kind != Decision      -- 完了は TODO と残論点だけ
  r.status' = s
  r.replacedBy' = r.replacedBy and r.rejected' = r.rejected
  keepRows[Row - r]
  Ledger' = Ledger
  -- 完了・取り下げになった行の候補は消す（REQ-M19）
  s in open_ => Candidate' = Candidate else Candidate' = Candidate - { d: Candidate | r in d.newer + d.older }
  keepCandidates[Candidate']
}

pred stutter {
  Ledger' = Ledger
  keepRows[Row]
  Candidate' = Candidate and keepCandidates[Candidate]
}

pred aiStep { (some r: Row | aiAddRow[r]) or (some n, o: Row | aiPropose[n, o]) }

fact transitions {
  always (
    stutter
    or aiStep
    or (some c: Candidate | humanConfirm[c])
    or (some c: Candidate | humanReject[c])
    or (some r: Row, s: Status | humanSetStatus[r, s])
  )
}

------------------------------------------------------------------ 確かめること（REQ-M25）
-- 検査の名前と P・R の番号・REQ-ID は、要件定義書の表 M-7 と対応する（REQ-M81。tests/test_promise_table.py が確かめる）

-- P1 置き換えがぐるぐる回らない（REQ-M15・M24）
assert NoCycle { always no r: Ledger | r in r.^replacedBy }

-- P2 置き換え済みの行にだけ置き換え先があり、置き換え先は台帳の行（REQ-M15）
assert ReplacedHasTarget {
  always all r: Ledger | (r.status = Replaced iff some r.replacedBy) and r.replacedBy in Ledger
}

-- P3 置き換えをたどると、置き換え済みでない行（その話の今の状態）に行き着く（REQ-M15・M24）
assert ChainEnds {
  always all r: Ledger | r.status = Replaced implies some e: r.^replacedBy | e.status != Replaced
}

-- P4 置き換え先は、古い行と同じ日か後に決まった、同じ種類の行（REQ-M24）
assert ReplaceForwardSameKind {
  always all r: Ledger | some r.replacedBy implies
    (r.decidedOn in r.replacedBy.decidedOn.prevs + r.replacedBy.decidedOn and r.replacedBy.kind = r.kind)
}

-- P5 置き換え済みは戻らず、置き換え先の番号も書き換わらない（REQ-M15・M24）
assert ReplacedIsFinal {
  always all r: Ledger | r.status = Replaced implies (r.status' = Replaced and r.replacedBy' = r.replacedBy)
}

-- P6 行は台帳から消えない（REQ-M15・M24）
assert RowsNeverDeleted { always all r: Ledger | after r in Ledger }

-- P7 決定事項は完了にならない（REQ-M14・M24）
assert DecisionNeverDone { always no r: Ledger | r.kind = Decision and r.status = Done }

-- P8 候補は、同じ種類で、有効か保留の行どうしにだけある（REQ-M19）
assert CandidatesOnlyOpen {
  always all c: Candidate | c.newer.kind = c.older.kind and (c.newer + c.older).status in open_
}

-- P9 AI の操作では、どの行の状態も置き換え先も変わらない（REQ-M16）
assert AiNeverChangesStatus {
  always (aiStep implies all r: Ledger | r.status' = r.status and r.replacedBy' = r.replacedBy)
}

-- P10 「違う」とした組は、もう候補に出ない（REQ-M20）
assert RejectedNotProposed {
  always all c: Candidate | c.newer not in c.older.rejected and c.older not in c.newer.rejected
}

-- P12 置き換えられるのは有効か保留の行で、置き換え先はその時に有効な行（REQ-M19・M20・M24）
assert OpenReplacedByActive {
  always all r: Ledger | (r.status != Replaced and after r.status = Replaced) implies
    (r.status in open_ and (r.replacedBy').status' = Active)
}

-- R1〜R6 起こせるべきこと（決まりがきつすぎて、起きるべきことが起きなくなっていないか）

-- R1 TODO は終われる（REQ-M14）
pred TodoCanFinish { eventually some t: Ledger | t.kind = Todo and t.status = Done }
-- R2 残論点は終われる（REQ-M14）
pred OpenIssueCanFinish { eventually some t: Ledger | t.kind = OpenIssue and t.status = Done }
-- R3 候補を確定して置き換えられる（REQ-M20）
pred ReplaceCanHappen { eventually some r: Ledger | r.status = Replaced }
-- R4 候補を「違う」とできる（REQ-M20）
pred RejectCanHappen { eventually some r: Ledger | some r.rejected }
-- R5 完了・取り下げを有効に戻せる（REQ-M24）。戻したあとの約束は上の check で確かめている
pred ReopenCanHappen { eventually some r: Ledger | r.status in Done + Withdrawn and after r.status = Active }
-- R6 置き換え先を取り下げてから戻しても、置き換えのつながりは残る（REQ-M15・M24）
pred ReopenTargetKeepsChain {
  eventually some r: Ledger | r.status = Replaced and r.replacedBy.status = Withdrawn
    and eventually r.replacedBy.status = Active
}

check NoCycle for 4 but 8 steps
check ReplacedHasTarget for 4 but 8 steps
check ChainEnds for 4 but 8 steps
check ReplaceForwardSameKind for 4 but 8 steps
check ReplacedIsFinal for 4 but 8 steps
check RowsNeverDeleted for 4 but 8 steps
check DecisionNeverDone for 4 but 8 steps
check CandidatesOnlyOpen for 4 but 8 steps
check AiNeverChangesStatus for 4 but 8 steps
check RejectedNotProposed for 4 but 8 steps
check OpenReplacedByActive for 4 but 8 steps
run TodoCanFinish for 4 but 8 steps
run OpenIssueCanFinish for 4 but 8 steps
run ReplaceCanHappen for 4 but 8 steps
run RejectCanHappen for 4 but 8 steps
run ReopenCanHappen for 4 but 8 steps
run ReopenTargetKeepsChain for 4 but 10 steps
