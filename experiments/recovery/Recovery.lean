-- One task, one executor, one send. Restart reads the last atomic snapshot.
inductive Phase where
  | ready | pending | submitted | accepted | verified | recheck | closed | failed
  deriving DecidableEq

inductive Event where
  | save_fail | crash_before | crash_after | lost | ack | refuse
  | invalid | restart | reject | accept | wrong_id | blank | verify_ok | verify_no | close
  deriving DecidableEq

structure Result where
  target : Phase
  recorded : Bool := false
  called : Bool := false
  deriving DecidableEq

def writable (p : Phase) : Bool := p == .ready
def verified (p : Phase) : Bool := p == .verified

-- Flags belong to this step only. A successful save commits pending.
def saveIntent (ok : Bool) : Result :=
  if ok then { target := .pending, recorded := true } else { target := .ready }

def handler (saved : Result) (outcome : Phase) : Result :=
  { saved with target := outcome, called := true }

-- none means interruption before the handler. The environment supplies its outcome.
def send (ok : Bool) (outcome : Option Phase) : Result :=
  let saved := saveIntent ok
  if saved.recorded then
    match outcome with
    | none => saved
    | some p => handler saved p
  else saved

-- reject and accept already require matching pin and authoritative evidence.
-- reject certifies never accepted. verify_ok is independent goal evidence.
def step (p : Phase) (e : Event) : Result :=
  match p, e with
  | .closed, _ | .failed, _ => { target := p }
  | .ready, .save_fail => send false none
  | .ready, .crash_before => send true none
  | .ready, .crash_after | .ready, .lost => send true (some .pending)
  | .ready, .ack => send true (some .submitted)
  | .ready, .refuse => send true (some .failed)
  | .pending, .reject => { target := .ready }
  | .pending, .accept => { target := .accepted }
  | .accepted, .close => { target := .closed }
  | _, .verify_ok => { target := .verified }
  | .verified, .verify_no => { target := .recheck }
  | _, _ => { target := p }

theorem save_failure (p : Phase) :
    step p .save_fail = { target := p } := by
  cases p <;> rfl

theorem call_requires_save (p : Phase) (e : Event) :
    (step p e).called = true →
    p = .ready ∧ (step p e).recorded = true ∧
    (e = .crash_after ∨ e = .lost ∨ e = .ack ∨ e = .refuse) := by
  cases p <;> cases e <;> decide

theorem only_verifier (p : Phase) (e : Event) :
    verified p = false → verified (step p e).target = true → e = .verify_ok := by
  cases p <;> cases e <;> decide

theorem terminal (e : Event) :
    step .closed e = { target := .closed } ∧ verified (step .closed e).target = false ∧
    step .failed e = { target := .failed } ∧ verified (step .failed e).target = false := by
  cases e <;> decide

theorem unlock (p : Phase) (e : Event) :
    writable p = false → writable (step p e).target = true →
    p = .pending ∧ e = .reject := by
  cases p <;> cases e <;> decide

-- The second component counts every handler entry, including interrupted calls.
def run : Phase → List Event → Phase × Nat
  | p, [] => (p, 0)
  | p, e :: es =>
    let r := step p e
    let rest := run r.target es
    (rest.1, rest.2 + (if r.called then 1 else 0))

theorem no_call (p : Phase) (e : Event) :
    writable p = false → (step p e).called = false := by
  cases p <;> cases e <;> decide

theorem run_blocked (p : Phase) (e : Event) (es : List Event) (h : writable p = false) :
    run p (e :: es) = run (step p e).target es := by
  rw [run, no_call p e h]
  rfl

theorem no_retry (p : Phase) (es : List Event)
    (hp : writable p = false) (hr : Event.reject ∉ es) :
    (run p es).2 = 0 := by
  induction es generalizing p with
  | nil => rfl
  | cons e es ih =>
    have hn : writable (step p e).target = false := by
      cases h : writable (step p e).target with
      | false => rfl
      | true =>
        have he := (unlock p e hp h).2
        exact False.elim (hr (he ▸ List.Mem.head es))
    have ht : Event.reject ∉ es := fun h => hr (.tail e h)
    rw [run_blocked p e es hp]
    exact ih _ hn ht

abbrev locked (p : Phase) : Prop := writable p = false ∧ p ≠ .pending

theorem stays_locked (p : Phase) (e : Event) :
    locked p → locked (step p e).target := by
  cases p <;> cases e <;> decide

-- Includes submitted, accepted, verified, recheck, closed and failed, even with reject.
theorem never_resend (p : Phase) (es : List Event) (hp : locked p) :
    locked (run p es).1 ∧ (run p es).2 = 0 := by
  induction es generalizing p with
  | nil => exact ⟨hp, rfl⟩
  | cons e es ih =>
    rw [run_blocked p e es hp.1]
    exact ih _ (stays_locked p e hp)

theorem retry_example :
    run .ready [.lost, .restart, .reject, .ack, .verify_ok] = (.verified, 2) := by
  decide

theorem recovery_example :
    run .ready [.crash_after, .restart, .accept, .verify_ok, .verify_no,
      .restart, .ack, .verify_ok] = (.verified, 1) := by
  decide

def phases : List (Phase × String) :=
  [(.ready, "ready"), (.pending, "pending"), (.submitted, "submitted"),
   (.accepted, "accepted"), (.verified, "verified"), (.recheck, "recheck"),
   (.closed, "closed"), (.failed, "failed")]

def events : List (Event × String) :=
  [(.save_fail, "save_fail"), (.crash_before, "crash_before"),
   (.crash_after, "crash_after"), (.lost, "lost"), (.ack, "ack"), (.refuse, "refuse"),
   (.invalid, "invalid"), (.restart, "restart"), (.reject, "reject"), (.accept, "accept"),
   (.wrong_id, "wrong_id"), (.blank, "blank"), (.verify_ok, "verify_ok"),
   (.verify_no, "verify_no"), (.close, "close")]

def bit (b : Bool) : String := if b then "1" else "0"

def main : IO Unit := do
  let out ← IO.getStdout
  out.write "source,event,target,recorded,called,writable,verified\n".toUTF8
  for (p, source) in phases do
    for (e, event) in events do
      let r := step p e
      let target := (phases.lookup r.target).getD "?"
      let row := String.intercalate "," [source, event, target, bit r.recorded,
        bit r.called, bit (writable r.target), bit (verified r.target)]
      out.write (row ++ "\n").toUTF8
