"""Pump.fun 6H Paper Sprint bot: Sniper + Dip-Reversion.

Original strategy written for this competition from the design study.
Two legs, both buying small and exiting fast:

  * Sniper: buy a launch in its first slots when the opening tape looks
    clean (small creator buy, few early buyers, creator has not sold,
    real SOL present, little run-up from the create price). Exit on a
    fast take-profit, a tight stop, a short max hold, a creator sell,
    or one large sell.
  * Dip-Reversion: buy a mature curve (age over 120 slots) that fell
    15-45% from its 120-slot high while the recent tape still shows
    buyers. Exit on take-profit, stop, a 40% recovery of the
    entry-to-high gap, or a long max hold.

A pacing probe buys a 0.01 SOL round trip on the most liquid curve
when filled orders fall behind the guardrail pace; it is insurance
for a quiet final window, not a profit leg.

Pure function of the batches it is fed: no clock, no randomness, no
network, no I/O, no environment reads. All money math is integer
lamports; price ratios are compared by cross-multiplication. Dicts
are only ever iterated in insertion order; sets are never iterated.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot

LAMPORTS_PER_SOL = 1_000_000_000
BPS = 10_000
SLIPPAGE_BPS = 10_000

# --- tunables (v2: proceeds-based exits, pilot-aligned sniper exits) ---
P = {
    "sniper_on": True,
    "rev_on": False,  # dropped: reversion-only graded -1.364 SOL on dev
    "probe_on": False,  # diagnosis run: no pacing probe
    # sniper leg
    "sniper_age_max": 3,
    "sniper_min_real": 300_000_000,      # 0.3 SOL, pilot-like: earlier, quieter launches
    "sniper_max_dev_buy": 2_500_000_000,   # 2.5 SOL
    "sniper_max_buyers": 3,
    "sniper_max_runup_bps": 11_000,        # price at most 1.10x the create price
    "sniper_stake": 100_000_000,           # 0.10 SOL
    "sniper_min_buy": 5_000_000,           # 0.005 SOL
    "sniper_tp_bps": 13_000,               # +30% vs cost: let runners run
    "sniper_sl_bps": 9_200,                # -8% vs cost: cut losers earlier
    "sniper_max_hold": 40,                 # slots: more time for a runner to appear
    "sniper_max_entries": 2,
    "sniper_cooldown": 50,                 # slots after an exit
    # dip-reversion leg
    "rev_min_age": 120,
    "rev_min_real": 1_000_000_000,         # 1 SOL
    "rev_strong_real": 5_000_000_000,      # 5 SOL: full-size tranche
    "rev_stake_strong": 50_000_000,        # 0.05 SOL
    "rev_stake_weak": 20_000_000,          # 0.02 SOL
    "rev_min_buy": 10_000_000,
    "rev_dip_lo_bps": 5_500,               # price at least 55% of the 120-slot high
    "rev_dip_hi_bps": 8_500,               # price at most 85% of the 120-slot high
    "rev_min_recent_buys": 6,              # buys among the last 10 trades
    "rev_tp_bps": 11_200,                  # +12% vs cost
    "rev_sl_bps": 8_800,                   # -12% vs cost
    "rev_recover_bps": 4_000,              # exit after recovering 40% of the entry->high gap
    "rev_recover_min_gap_bps": 12_000,     # recovery exit needs a high 20% over entry first
    "rev_max_hold": 150,                   # slots
    "rev_cooldown": 100,
    "rev_max_weak_open": 2,
    # risk
    "max_positions": 5,
    "max_exposure": 2_000_000_000,         # 2 SOL at cost
    "dd_brake_bps": 7_000,                 # stop new entries below 70% of peak equity
    "dd_resume_bps": 8_000,                # resume above 80% of peak equity
    "complete_hold_real": 60_000_000_000,  # 60 SOL: skip max-hold, ride to completion
    "big_sell": 1_000_000_000,             # 1 SOL single sell exits a position
    # pacing probe (guardrail insurance for a quiet final window)
    "probe_target_fills": 200,
    "probe_window_slots": 54_000,          # 6h at ~0.4 s/slot
    "probe_behind": 20,
    "probe_cooldown": 500,
    "probe_max": 40,
    "probe_size": 10_000_000,              # 0.01 SOL round trip
}


class Coin:
    """Per-mint tape read from the batch events, in first-seen order."""

    __slots__ = (
        "mint", "creator", "created_slot", "first_seen_slot",
        "create_vq", "create_vt", "dev_buy", "dev_sold", "buyers",
        "recent", "samples", "entries", "cool_sniper_until",
        "cool_rev_until",
    )

    def __init__(self, mint, slot):
        self.mint = mint
        self.creator = None
        self.created_slot = None
        self.first_seen_slot = slot
        self.create_vq = 0
        self.create_vt = 0
        self.dev_buy = 0
        self.dev_sold = False
        self.buyers = {}          # distinct non-creator buyers, membership + count only
        self.recent = []          # last 10 trades: (is_buy, sol_amount)
        self.samples = []         # price samples: (slot, vq, vt), only while a candidate
        self.entries = 0          # sniper entries filled on this coin
        self.cool_sniper_until = 0
        self.cool_rev_until = 0


class Pos:
    """What this bot knows about one open position."""

    __slots__ = ("leg", "entry_vq", "entry_vt", "entry_slot", "tranches", "weak")

    def __init__(self, leg, entry_vq, entry_vt, entry_slot, weak):
        self.leg = leg
        self.entry_vq = entry_vq
        self.entry_vt = entry_vt
        self.entry_slot = entry_slot
        self.tranches = 1
        self.weak = weak


class Bot:
    def __init__(self):
        self.coins = {}           # mint -> Coin, insertion order
        self.young = []           # (mint, created_slot) still inside the sniper window
        self.candidates = {}      # mint -> 1, mature-curve watch list for reversion
        self.pos_info = {}        # mint -> Pos
        self.pending_buys = {}    # client_id -> (mint, leg, vq, vt, slot, weak)
        self.held_prev = []       # mints held at the previous batch, insertion order
        self.first_slot = None
        self.fills = 0
        self.probes = 0
        self.last_probe_slot = -10 ** 9
        self.peak_equity = 0
        self.brake = False
        self.max_candidates = 0

    # -- helpers ---------------------------------------------------------

    def coin_for(self, mint, slot):
        coin = self.coins.get(mint)
        if coin is None:
            coin = Coin(mint, slot)
            self.coins[mint] = coin
        return coin

    @staticmethod
    def price_bps(vq, vt, ref_vq, ref_vt):
        """Price (vq/vt) as bps of a reference price (ref_vq/ref_vt)."""
        return vq * ref_vt * BPS // (vt * ref_vq)

    def position_value(self, state, mint, holding):
        """What selling the whole position would pay now, after curve fees.

        Selling `tokens` against the bonding curve pays
        tokens*vq/(vt+tokens) before the 95+30 bps curve fees, not the
        spot quote tokens*vq/vt: the spot quote overstates proceeds.
        """
        curve = state.curves.get(mint)
        if curve is None or curve.virtual_token_reserves <= 0:
            return holding.cost_lamports
        tokens = holding.token_amount
        vq = curve.virtual_quote_reserves
        vt = curve.virtual_token_reserves
        gross = tokens * vq // (vt + tokens)
        return gross - gross * 125 // BPS

    def equity(self, state):
        total = state.cash
        for mint, holding in state.positions.items():
            total += self.position_value(state, mint, holding)
        return total

    # -- event tape ------------------------------------------------------

    def apply_events(self, state, batch, exit_now):
        slot = batch["slot"]
        for e in batch["events"]:
            kind = e["event"]
            mint = e["mint"]
            if kind == "CreateEvent":
                coin = self.coin_for(mint, slot)
                coin.creator = e["creator"]
                coin.created_slot = e["slot"]
                coin.create_vq = int(e["virtual_quote_reserves"])
                coin.create_vt = int(e["virtual_token_reserves"])
                self.young.append((mint, e["slot"]))
            elif kind == "TradeEvent":
                coin = self.coin_for(mint, slot)
                if coin.creator is None:
                    coin.creator = e.get("creator")
                is_buy = e["is_buy"]
                user = e["user"]
                sol = int(e["sol_amount"])
                if is_buy and user == coin.creator:
                    coin.dev_buy += sol
                elif not is_buy and user == coin.creator:
                    coin.dev_sold = True
                    if mint in state.positions:
                        exit_now[mint] = 1
                elif is_buy:
                    coin.buyers[user] = 1
                elif not is_buy and sol >= P["big_sell"]:
                    if mint in state.positions:
                        exit_now[mint] = 1
                coin.recent.append((is_buy, sol))
                if len(coin.recent) > 10:
                    del coin.recent[0]
                curve = state.curves.get(mint)
                if (
                    curve is not None
                    and not curve.complete
                    and curve.real_quote_reserves >= P["rev_min_real"]
                ):
                    self.candidates[mint] = 1
            else:  # CompleteEvent
                if mint in self.candidates:
                    del self.candidates[mint]

    # -- fills -----------------------------------------------------------

    def apply_fills(self, batch):
        for f in batch["fills"]:
            if f["status"] == "filled":
                self.fills += 1
            cid = f["client_id"]
            pending = self.pending_buys.get(cid)
            if pending is None:
                continue
            del self.pending_buys[cid]
            if f["status"] != "filled" or f["side"] != "buy":
                continue
            mint, leg, vq, vt, decided_slot, weak = pending
            pos = self.pos_info.get(mint)
            if pos is None:
                self.pos_info[mint] = Pos(leg, vq, vt, f["slot"], weak)
                if leg == "sniper":
                    coin = self.coins.get(mint)
                    if coin is not None:
                        coin.entries += 1
            else:
                pos.tranches += 1

    # -- exits -----------------------------------------------------------

    def decide_exits(self, state, batch, exit_now, pending_sell_mints, orders):
        slot = batch["slot"]
        for mint, holding in state.positions.items():
            if mint in pending_sell_mints:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            pos = self.pos_info.get(mint)
            if pos is None:
                continue
            if curve.virtual_token_reserves <= 0:
                continue
            value = self.position_value(state, mint, holding)
            cost = holding.cost_lamports
            if cost <= 0:
                continue
            gain_bps = (value - cost) * BPS // cost
            hold = slot - pos.entry_slot
            near_complete = curve.real_quote_reserves >= P["complete_hold_real"]
            sell = False
            if mint in exit_now:
                sell = True
            elif pos.leg == "probe":
                sell = True
            elif pos.leg == "sniper":
                if gain_bps >= P["sniper_tp_bps"] - BPS:
                    sell = True
                elif gain_bps <= P["sniper_sl_bps"] - BPS:
                    sell = True
                elif hold >= P["sniper_max_hold"] and not near_complete:
                    sell = True
            elif pos.leg == "reversion":
                if gain_bps >= P["rev_tp_bps"] - BPS:
                    sell = True
                elif gain_bps <= P["rev_sl_bps"] - BPS:
                    sell = True
                elif hold >= P["rev_max_hold"] and not near_complete:
                    sell = True
                else:
                    high = self.window_high(mint, slot)
                    if high is not None:
                        high_vq, high_vt = high
                        high_bps = self.price_bps(high_vq, high_vt, pos.entry_vq, pos.entry_vt)
                        if high_bps >= P["rev_recover_min_gap_bps"]:
                            now_bps = self.price_bps(
                                curve.virtual_quote_reserves,
                                curve.virtual_token_reserves,
                                pos.entry_vq,
                                pos.entry_vt,
                            )
                            if now_bps - BPS >= (high_bps - BPS) * P["rev_recover_bps"] // BPS:
                                sell = True
            if sell:
                orders.append(
                    {
                        "side": "sell",
                        "client_id": state.client_id(),
                        "mint": mint,
                        "token_amount": holding.token_amount,
                        "max_slippage_bps": SLIPPAGE_BPS,
                    }
                )

    def window_high(self, mint, slot):
        """Highest sampled price over the last 120 slots, or None."""
        coin = self.coins.get(mint)
        if coin is None or not coin.samples:
            return None
        best_vq = 0
        best_vt = 1
        found = False
        for s_slot, vq, vt in coin.samples:
            if s_slot < slot - 120:
                continue
            if vt <= 0:
                continue
            if not found or vq * best_vt > best_vq * vt:
                best_vq = vq
                best_vt = vt
                found = True
        if not found:
            return None
        return (best_vq, best_vt)

    # -- entries ---------------------------------------------------------

    def try_buy(self, state, orders, mint, amount, leg, weak):
        if len(orders) >= state.hello["caps"]["max_orders_per_batch"]:
            return False
        # state.pending does not yet hold this batch's orders, so count them here.
        sent_buys = 0
        sent_quote = 0
        for o in orders:
            if o["side"] == "buy":
                sent_buys += 1
                sent_quote += o["quote_lamports"]
        if state.committed_position_count() + sent_buys + (0 if mint in state.positions else 1) > P["max_positions"]:
            return False
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            return False
        cap = state.max_buy_lamports(mint)
        if cap <= 0:
            return False
        if amount > cap:
            amount = cap
        if amount < P["sniper_min_buy"]:
            return False
        tx = state.tx_fee_lamports()
        if state.free_cash_lamports() - sent_quote - tx * sent_buys < amount + tx:
            return False
        committed_cost = 0
        for holding in state.positions.values():
            committed_cost += holding.cost_lamports
        for pending in state.pending.values():
            if pending.order["side"] == "buy":
                committed_cost += int(pending.order["quote_lamports"])
        if committed_cost + sent_quote + amount > P["max_exposure"]:
            return False
        cid = state.client_id()
        self.pending_buys[cid] = (
            mint,
            leg,
            curve.virtual_quote_reserves,
            curve.virtual_token_reserves,
            state.slot,
            weak,
        )
        orders.append(
            {
                "side": "buy",
                "client_id": cid,
                "mint": mint,
                "quote_lamports": amount,
                "max_slippage_bps": SLIPPAGE_BPS,
            }
        )
        return True

    def sniper_entries(self, state, batch, orders, pending_buy_mints):
        slot = batch["slot"]
        kept = []
        for mint, created_slot in self.young:
            if slot - created_slot > P["sniper_age_max"]:
                continue
            kept.append((mint, created_slot))
        self.young = kept
        if self.brake:
            return
        for mint, created_slot in self.young:
            if len(orders) >= state.hello["caps"]["max_orders_per_batch"]:
                return
            coin = self.coins.get(mint)
            if coin is None or coin.entries >= P["sniper_max_entries"]:
                continue
            if mint in pending_buy_mints:
                continue
            if slot < coin.cool_sniper_until:
                continue
            if coin.dev_sold or coin.dev_buy > P["sniper_max_dev_buy"]:
                continue
            if len(coin.buyers) > P["sniper_max_buyers"]:
                continue
            pos = self.pos_info.get(mint)
            if pos is not None and pos.leg != "sniper":
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            if curve.real_quote_reserves < P["sniper_min_real"]:
                continue
            if coin.create_vt <= 0 or curve.virtual_token_reserves <= 0:
                continue
            runup_bps = self.price_bps(
                curve.virtual_quote_reserves,
                curve.virtual_token_reserves,
                coin.create_vq,
                coin.create_vt,
            )
            if runup_bps > P["sniper_max_runup_bps"]:
                continue
            self.try_buy(state, orders, mint, P["sniper_stake"], "sniper", False)

    def reversion_entries(self, state, batch, orders, pending_buy_mints, pending_sell_mints):
        slot = batch["slot"]
        if len(self.candidates) > self.max_candidates:
            self.max_candidates = len(self.candidates)
        # Second tranche on a held one-tranche reversion position first.
        for mint, pos in self.pos_info.items():
            if pos.leg != "reversion" or pos.tranches != 1:
                continue
            if mint in pending_buy_mints or mint in pending_sell_mints:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            if curve.virtual_token_reserves <= 0 or pos.entry_vt <= 0:
                continue
            now_bps = self.price_bps(
                curve.virtual_quote_reserves,
                curve.virtual_token_reserves,
                pos.entry_vq,
                pos.entry_vt,
            )
            if now_bps < 9_500 or now_bps > 10_500:
                continue
            stake = P["rev_stake_strong"] if not pos.weak else P["rev_stake_weak"]
            self.try_buy(state, orders, mint, stake, "reversion", pos.weak)
        if self.brake:
            return
        weak_open = 0
        for mint, pos in self.pos_info.items():
            if pos.leg == "reversion" and pos.weak:
                weak_open += 1
        for mint in list(self.candidates):
            if len(orders) >= state.hello["caps"]["max_orders_per_batch"]:
                return
            if mint in state.positions or mint in pending_buy_mints:
                continue
            coin = self.coins.get(mint)
            if coin is None:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                del self.candidates[mint]
                continue
            # Sample this batch's price, then prune old samples.
            if curve.virtual_token_reserves > 0:
                if not coin.samples or coin.samples[-1][0] < slot:
                    coin.samples.append(
                        (slot, curve.virtual_quote_reserves, curve.virtual_token_reserves)
                    )
                while coin.samples and coin.samples[0][0] < slot - 150:
                    del coin.samples[0]
            created = coin.created_slot
            if created is None:
                created = coin.first_seen_slot
            if slot - created <= P["rev_min_age"]:
                continue
            if slot < coin.cool_rev_until:
                continue
            if curve.real_quote_reserves < P["rev_min_real"]:
                continue
            if len(coin.recent) < 10 or not coin.recent[-1][0]:
                continue
            buys = 0
            for is_buy, _sol in coin.recent:
                if is_buy:
                    buys += 1
            if buys < P["rev_min_recent_buys"]:
                continue
            high = self.window_high(mint, slot)
            if high is None:
                continue
            high_vq, high_vt = high
            now_bps = self.price_bps(
                curve.virtual_quote_reserves,
                curve.virtual_token_reserves,
                high_vq,
                high_vt,
            )
            if now_bps < P["rev_dip_lo_bps"] or now_bps > P["rev_dip_hi_bps"]:
                continue
            strong = curve.real_quote_reserves >= P["rev_strong_real"]
            if not strong and weak_open >= P["rev_max_weak_open"]:
                continue
            stake = P["rev_stake_strong"] if strong else P["rev_stake_weak"]
            if self.try_buy(state, orders, mint, stake, "reversion", not strong):
                if not strong:
                    weak_open += 1

    def probe_entry(self, state, batch, orders, pending_buy_mints):
        slot = batch["slot"]
        if not P["probe_on"]:
            return
        if self.first_slot is None:
            return
        if slot - self.last_probe_slot < P["probe_cooldown"]:
            return
        elapsed = slot - self.first_slot
        if elapsed < 1_000:
            return
        expected = P["probe_target_fills"] * elapsed // P["probe_window_slots"]
        if self.fills + P["probe_behind"] >= expected:
            return
        best_mint = None
        best_real = 0
        for mint, curve in state.curves.items():
            if curve.complete or mint in state.positions or mint in pending_buy_mints:
                continue
            if curve.real_quote_reserves <= best_real:
                continue
            if state.max_buy_lamports(mint) < P["probe_size"]:
                continue
            best_mint = mint
            best_real = curve.real_quote_reserves
        if best_mint is None:
            return
        if self.try_buy(state, orders, best_mint, P["probe_size"], "probe", False):
            self.probes += 1
            self.last_probe_slot = slot

    # -- main callback ---------------------------------------------------

    def on_batch(self, state, batch):
        slot = batch["slot"]
        if self.first_slot is None:
            self.first_slot = slot
        self.apply_fills(batch)
        exit_now = {}
        self.apply_events(state, batch, exit_now)

        # Positions that vanished since the last batch: exited or closed.
        current = state.positions
        for mint in self.held_prev:
            if mint not in current:
                pos = self.pos_info.get(mint)
                if pos is not None:
                    coin = self.coins.get(mint)
                    if coin is not None:
                        if pos.leg == "sniper":
                            coin.cool_sniper_until = slot + P["sniper_cooldown"]
                        elif pos.leg == "reversion":
                            coin.cool_rev_until = slot + P["rev_cooldown"]
                    del self.pos_info[mint]
        self.held_prev = []
        for mint in current:
            self.held_prev.append(mint)

        # Global drawdown brake on peak equity.
        eq = self.equity(state)
        if eq > self.peak_equity:
            self.peak_equity = eq
        if not self.brake and eq * BPS < self.peak_equity * P["dd_brake_bps"]:
            self.brake = True
        elif self.brake and eq * BPS > self.peak_equity * P["dd_resume_bps"]:
            self.brake = False

        pending_buy_mints = {}
        pending_sell_mints = {}
        for pending in state.pending.values():
            if pending.order["side"] == "buy":
                pending_buy_mints[pending.order["mint"]] = 1
            else:
                pending_sell_mints[pending.order["mint"]] = 1

        orders = []
        # Exits first, skipping mints that already have a sell in flight.
        for mint in list(pending_sell_mints):
            exit_now.pop(mint, None)
        self.decide_exits(state, batch, exit_now, pending_sell_mints, orders)
        # Entries, in priority order: sniper, reversion, pacing probe.
        if P["sniper_on"]:
            self.sniper_entries(state, batch, orders, pending_buy_mints)
        if P["rev_on"]:
            self.reversion_entries(state, batch, orders, pending_buy_mints, pending_sell_mints)
        self.probe_entry(state, batch, orders, pending_buy_mints)
        return orders

    def on_done(self, _state, _done):
        sys.stderr.write(
            "sniper-dip bot done: batches seen, fills=%d probes=%d max_candidates=%d coins=%d\n"
            % (self.fills, self.probes, self.max_candidates, len(self.coins))
        )


BOT = Bot()


def on_batch(state, batch):
    return BOT.on_batch(state, batch)


def on_done(state, done):
    BOT.on_done(state, done)


makefun_bot.run(on_batch, on_done=on_done)
