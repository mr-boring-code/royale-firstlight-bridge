mod battle;

use std::collections::{HashMap, HashSet, VecDeque};

use pyo3::prelude::*;

type CardId = i64;
type Tile = (i32, i32);
type LegalCard = (CardId, usize, Vec<Tile>);

#[derive(Clone)]
struct Action {
    card_id: CardId,
    tile: Tile,
    due_tick: i64,
    defense_tracks: Vec<i64>,
    defense_tiles: Option<HashSet<Tile>>,
}

#[pyclass(frozen, module = "bridge._scheduler")]
struct Dispatch {
    action: Action,
    #[pyo3(get)]
    hand_index: Option<usize>,
    #[pyo3(get)]
    retry: bool,
    #[pyo3(get)]
    drop_reason: Option<&'static str>,
}

#[pymethods]
impl Dispatch {
    #[getter]
    fn card_id(&self) -> CardId {
        self.action.card_id
    }

    #[getter]
    fn tile(&self) -> Tile {
        self.action.tile
    }

    #[getter]
    fn defense_tracks(&self) -> Vec<i64> {
        self.action.defense_tracks.clone()
    }
}

struct Receipt {
    frame: i64,
    action: Action,
    retry: bool,
}

#[pyclass(module = "bridge._scheduler")]
#[derive(Default)]
struct PlayScheduler {
    queue: VecDeque<Action>,
    submitted: HashSet<CardId>,
    receipt: Option<Receipt>,
    retries: HashMap<CardId, Action>,
    hand: HashMap<CardId, usize>,
}

#[pymethods]
impl PlayScheduler {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn end(&mut self, battle_ended: bool) {
        if battle_ended {
            *self = Self::default();
        } else {
            // An unreadable screen interrupts the episode, not the battle.
            self.queue.clear();
        }
    }

    fn observe(
        &mut self,
        hand: HashMap<CardId, usize>,
        resolution: Option<(i64, CardId, bool)>,
    ) -> bool {
        let mut matched = false;
        if let (Some(receipt), Some((frame, card_id, failed))) = (&self.receipt, resolution) {
            if receipt.frame == frame && receipt.action.card_id == card_id {
                if failed && !receipt.retry {
                    self.retries.insert(card_id, receipt.action.clone());
                }
                self.receipt = None;
                matched = true;
            }
        }
        // A partial read cannot prove that a card left the player's hand.
        if hand.len() == 4 {
            self.submitted.retain(|id| hand.contains_key(id));
            self.retries.retain(|id, _| hand.contains_key(id));
        }
        self.hand = hand;
        matched
    }

    fn enqueue(
        &mut self,
        card_id: CardId,
        tile: Tile,
        due_tick: i64,
        defense_tracks: Vec<i64>,
        defense_tiles: Option<Vec<Tile>>,
    ) {
        self.queue.push_back(Action {
            card_id,
            tile,
            due_tick,
            defense_tracks,
            defense_tiles: defense_tiles.map(|tiles| tiles.into_iter().collect()),
        });
    }

    #[getter]
    fn queued(&self) -> bool {
        !self.queue.is_empty()
    }

    fn submitted(&self, card_id: CardId) -> bool {
        self.submitted.contains(&card_id)
    }

    fn due(&self, tick: i64) -> bool {
        self.queue
            .front()
            .is_some_and(|action| action.due_tick <= tick)
    }

    fn take_due(&mut self, tick: i64, pending: bool) -> Option<Dispatch> {
        if pending || !self.due(tick) {
            return None;
        }
        let action = self.queue.pop_front()?;
        let hand_index = self.hand.get(&action.card_id).copied();
        let drop_reason = if hand_index.is_none() {
            Some("card_not_in_hand")
        } else if self.submitted.contains(&action.card_id) {
            Some("card_already_submitted")
        } else {
            None
        };
        Some(Dispatch {
            action,
            hand_index,
            retry: false,
            drop_reason,
        })
    }

    fn needs_retry(&self, card_id: CardId) -> bool {
        self.retries.contains_key(&card_id)
    }

    fn take_retry(&mut self, legal: Vec<LegalCard>) -> Option<Dispatch> {
        for (card_id, slot, tiles) in legal {
            let Some(previous) = self.retries.get(&card_id) else {
                continue;
            };
            if self.hand.get(&card_id) != Some(&slot) {
                continue;
            }
            let origin = previous.tile;
            let tile = tiles
                .into_iter()
                .filter(|tile| *tile != origin && (origin.1 != 0 || tile.1 > 0))
                .filter(|tile| {
                    previous
                        .defense_tiles
                        .as_ref()
                        .is_none_or(|mask| mask.contains(tile))
                })
                .min_by_key(|&(x, y)| {
                    (
                        i64::from(x.abs_diff(origin.0)) + i64::from(y.abs_diff(origin.1)),
                        x,
                        y,
                    )
                });
            if let Some(tile) = tile {
                let mut action = self.retries.remove(&card_id)?;
                action.tile = tile;
                return Some(Dispatch {
                    action,
                    hand_index: Some(slot),
                    retry: true,
                    drop_reason: None,
                });
            }
        }
        None
    }

    fn accepted(&mut self, play: &Dispatch, frame: Option<i64>) {
        self.submitted.insert(play.action.card_id);
        self.receipt = frame.map(|frame| Receipt {
            frame,
            action: play.action.clone(),
            retry: play.retry,
        });
    }
}

#[pymodule]
fn _scheduler(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<battle::BattleSession>()?;
    module.add_class::<PlayScheduler>()?;
    module.add_class::<Dispatch>()?;
    Ok(())
}
