use pyo3::prelude::*;

#[derive(Clone, Copy, PartialEq)]
enum Phase {
    Waiting,
    Ready,
    Matching,
    Playing,
    Spectating,
    Finished,
    FinishedExisting,
    LobbyAfter,
    ReadingDeck,
    Reconfiguring,
}

use Phase::*;

impl Phase {
    fn name(self) -> &'static str {
        match self {
            Waiting => "waiting",
            Ready => "ready",
            Matching => "matching",
            Playing => "playing",
            Spectating => "spectating",
            Finished => "finished",
            FinishedExisting => "finished_existing",
            LobbyAfter => "lobby_after",
            ReadingDeck => "reading_deck",
            Reconfiguring => "reconfiguring",
        }
    }
}

/// A new session is armed by two consecutive lobby observations.
/// A terminal session can never be rearmed by stale frames.
#[pyclass(module = "bridge._scheduler")]
pub struct BattleSession {
    phase: Phase,
    #[pyo3(get)]
    armed: bool,
    saw_lobby: bool,
}

#[pymethods]
impl BattleSession {
    #[new]
    fn new() -> Self {
        Self {
            phase: Waiting,
            armed: false,
            saw_lobby: false,
        }
    }

    #[getter]
    fn phase(&self) -> &'static str {
        self.phase.name()
    }

    fn observe(&mut self, screen: &str) {
        let result = matches!(screen, "end_of_game" | "bypass_end_of_game");
        match self.phase {
            Finished | FinishedExisting | LobbyAfter | ReadingDeck | Reconfiguring => return,
            Playing => {
                if result {
                    self.phase = Finished;
                } else if screen == "lobby" {
                    self.phase = LobbyAfter;
                }
                return;
            }
            _ => {}
        }
        if screen == "lobby" {
            if self.saw_lobby {
                self.armed = true;
                self.phase = Ready;
            }
            self.saw_lobby = true;
            return;
        }
        self.saw_lobby = false;
        if screen == "in_game" {
            self.phase = if self.armed { Playing } else { Spectating };
        } else if result {
            self.armed = false;
            self.phase = if self.phase == Spectating {
                FinishedExisting
            } else {
                Waiting
            };
        } else if self.phase != Spectating {
            self.phase = if self.armed { Matching } else { Waiting };
        }
    }

    fn begin_deck_read(&mut self) -> bool {
        if !matches!(self.phase, Waiting | Ready | Matching) {
            return false;
        }
        self.armed = false;
        self.saw_lobby = false;
        self.phase = ReadingDeck;
        true
    }

    fn end_deck_read(&mut self) {
        if self.phase == ReadingDeck {
            self.phase = Waiting;
        }
    }

    fn begin_swap(&mut self, from_screen: bool) -> bool {
        let required = if from_screen { ReadingDeck } else { Ready };
        if self.phase != required {
            return false;
        }
        self.phase = Reconfiguring;
        true
    }

    fn cancel_swap(&mut self) {
        if self.phase == Reconfiguring {
            self.armed = false;
            self.saw_lobby = false;
            self.phase = Waiting;
        }
    }
}
