"""
app.py — NSE Options Assistant
--------------------------------
Two-phase intraday options trading assistant.
Phase 1: Find the right CE/PE to buy
Phase 2: Monitor live and get exit signals

Runs in DEMO MODE (yfinance) when KITE_ACCESS_TOKEN is not set.
Switch to LIVE MODE by adding valid Kite access token to .env
"""

import streamlit as st
import anthropic
import json
import os
import time
from datetime import datetime
from pathlib import Path
from dotenv import load_dotenv
import pandas as pd
import plotly.graph_objects as go

from signal_engine import get_trend_signal, get_exit_signal
from state import ActiveTrade

load_dotenv()

# ── Underlying options list ────────────────────────────────────────────────

ALL_UNDERLYINGS = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX"]

LOT_SIZES = {
    "NIFTY":      50,
    "BANKNIFTY":  15,
    "FINNIFTY":   40,
    "MIDCPNIFTY": 75,
    "SENSEX":     10,
}

ATM_STEPS = {
    "NIFTY":      50,
    "BANKNIFTY":  100,
    "FINNIFTY":   50,
    "MIDCPNIFTY": 25,
    "SENSEX":     100,
}

# ── Mode detection ─────────────────────────────────────────────────────────

def is_live_mode() -> bool:
    token = os.getenv("KITE_ACCESS_TOKEN", "").strip()
    return len(token) > 10

LIVE_MODE = is_live_mode()

if LIVE_MODE:
    import kite_client as kite
    from data_engine import get_index_snapshot, get_atm_options, get_candles_with_indicators
else:
    from demo_engine import (get_index_snapshot, get_atm_options,
                              get_candles_with_indicators, get_option_live_price)

# ── Skills loader ──────────────────────────────────────────────────────────

def load_skills() -> str:
    skills_dir = Path("skills")
    text = ""
    for f in sorted(skills_dir.glob("*/SKILL.md")):
        text += f"\n\n---\n## Skill: {f.parent.name}\n{f.read_text()}"
    return text

SKILLS = load_skills()
CLAUDE = anthropic.Anthropic()

def ask_claude(system: str, messages: list) -> str:
    resp = CLAUDE.messages.create(
        model="claude-sonnet-4-20250514",
        max_tokens=1500,
        system=system,
        messages=messages
    )
    return resp.content[0].text

# ── Page config ────────────────────────────────────────────────────────────

st.set_page_config(
    page_title="NSE Options Assistant",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded"
)

# ── Session state ──────────────────────────────────────────────────────────

defaults = {
    "phase1_msgs":   [],
    "phase2_msgs":   [],
    "active_trade":  ActiveTrade(),
    "monitor_on":    False,
    "scan_done":     False,
    "scan_snapshot": {},
    "scan_options":  [],
    "underlying":    "NIFTY",
    "budget":        4000,
}
for k, v in defaults.items():
    if k not in st.session_state:
        st.session_state[k] = v

# ── Sidebar ────────────────────────────────────────────────────────────────

with st.sidebar:
    st.header("NSE Options Assistant")

    if LIVE_MODE:
        st.success("Kite Connect — LIVE")
        st.caption("Real-time data active")
    else:
        st.warning("DEMO MODE")
        st.caption("Using yfinance (15-min delay)")
        st.caption("Add KITE_ACCESS_TOKEN to .env for live trading")

    st.divider()

    # Kite login (demo mode only)
    if not LIVE_MODE:
        with st.expander("Connect Kite (for live mode)"):
            api_key = os.getenv("KITE_API_KEY", "")
            if api_key:
                from kiteconnect import KiteConnect
                _kite = KiteConnect(api_key=api_key)
                st.markdown(f"[Login to Kite]({_kite.login_url()})")
                req_token = st.text_input("Paste request_token:")
                if st.button("Activate Live Mode") and req_token.strip():
                    try:
                        from kite_client import complete_login
                        token = complete_login(req_token.strip())
                        os.environ["KITE_ACCESS_TOKEN"] = token
                        env_path = Path(".env")
                        lines = env_path.read_text().splitlines()
                        new_lines = [
                            f"KITE_ACCESS_TOKEN={token}" if l.startswith("KITE_ACCESS_TOKEN") else l
                            for l in lines
                        ]
                        env_path.write_text("\n".join(new_lines))
                        st.success("Live mode activated! Restart app.")
                    except Exception as e:
                        st.error(f"Login failed: {e}")
            else:
                st.caption("Add KITE_API_KEY to .env first")

    st.divider()
    st.caption(f"Time: {datetime.now().strftime('%H:%M:%S IST')}")

    # Market hours indicator
    now    = datetime.now()
    hour   = now.hour
    minute = now.minute
    market_open = (hour == 9 and minute >= 15) or (9 < hour < 15) or (hour == 15 and minute == 0)
    best_window = (hour == 9 and minute >= 45) or (10 <= hour <= 11) or (hour == 11 and minute <= 30)

    if market_open:
        if best_window:
            st.success("Best trading window")
        elif hour >= 14 and minute >= 30:
            st.error("Exit only — no new entries")
        else:
            st.info("Market open")
    else:
        st.warning("Market closed")

    # Underlying info box
    st.divider()
    st.markdown("**Lot sizes**")
    for sym, ls in LOT_SIZES.items():
        st.caption(f"{sym}: {ls} units")

# ══════════════════════════════════════════════════════════════════════════
# TABS
# ══════════════════════════════════════════════════════════════════════════

tab1, tab2 = st.tabs(["Phase 1 — Find Trade", "Phase 2 — Monitor & Exit"])

# ══════════════════════════════════════════════════════════════════════════
# PHASE 1 — FIND TRADE
# ══════════════════════════════════════════════════════════════════════════

with tab1:
    st.subheader("Find the right option to buy")

    if not LIVE_MODE:
        st.info("Running in demo mode — data is real but ~15 min delayed. Perfect for learning and testing strategy.")

    # Controls row
    col1, col2, col3, col4 = st.columns([2, 2, 2, 1])
    underlying = col1.selectbox(
        "Underlying",
        ALL_UNDERLYINGS,
        key="underlying_select",
        help="FINNIFTY expiry=Tue | MIDCPNIFTY expiry=Mon | SENSEX expiry=Fri"
    )
    budget   = col2.number_input("Budget per lot (₹)", 2000, 5000, 4000, step=500, key="budget_input")
    col3.write("")
    col3.write("")
    scan_btn = col3.button("Scan live data", use_container_width=True)

    # Show lot size info for selected underlying
    ls   = LOT_SIZES.get(underlying, 50)
    step = ATM_STEPS.get(underlying, 50)
    col4.metric("Lot size", f"{ls} units")

    if scan_btn:
        with st.spinner(f"Fetching {underlying} data..."):
            try:
                snap = get_index_snapshot(underlying)
                opts = get_atm_options(underlying, budget)
                st.session_state.scan_snapshot = snap
                st.session_state.scan_options  = opts
                st.session_state.scan_done     = True
                st.session_state.underlying    = underlying
                st.session_state.budget        = budget
            except Exception as e:
                st.error(f"Data fetch error: {e}")

    # ── Scan results ────────────────────────────────────────────────────
    if st.session_state.scan_done:
        snap = st.session_state.scan_snapshot
        opts = st.session_state.scan_options
        und  = st.session_state.underlying

        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric(und,         f"₹{snap.get('ltp', 0):,.2f}",  f"{snap.get('change_pct', 0)}%")
        m2.metric("Direction", snap.get("direction", "—"))
        m3.metric("Day High",  f"₹{snap.get('high', 0):,.2f}")
        m4.metric("Day Low",   f"₹{snap.get('low', 0):,.2f}")
        m5.metric("Prev Close",f"₹{snap.get('prev_close', 0):,.2f}")

        st.caption(f"Data: {snap.get('data_source', 'live')} | Lot: {snap.get('lot_size', ls)} units | Strike step: ₹{snap.get('step', step)}")

        # FINNIFTY warning
        if und == "FINNIFTY":
            st.warning("FINNIFTY: yfinance data may be limited. If chart is empty, data unavailable — try NIFTY or BANKNIFTY.")
        if und == "MIDCPNIFTY":
            st.warning("MIDCPNIFTY: Less liquid than NIFTY/BANKNIFTY. Wider spreads — be cautious with entries.")

        # Options chain
        if opts:
            st.markdown("#### Available options within budget")
            df_opts = pd.DataFrame(opts)
            display_cols = ["strike", "type", "symbol", "ltp", "oi", "volume", "lot_cost", "iv_pct", "dte"]
            display_cols = [c for c in display_cols if c in df_opts.columns]
            df_display = df_opts[display_cols].copy()
            df_display.columns = [c.replace("_", " ").title() for c in display_cols]

            atm_step   = ATM_STEPS.get(und, 50)
            atm_strike = round(snap.get("ltp", 0) / atm_step) * atm_step

            def highlight_atm(row):
                if row.get("Strike", 0) == atm_strike:
                    return ["background-color: #1a3a1a"] * len(row)
                return [""] * len(row)

            st.dataframe(
                df_display.style.apply(highlight_atm, axis=1),
                use_container_width=True,
                hide_index=True
            )
            st.caption(f"Highlighted = ATM strike ({atm_strike}). DTE = days to expiry. IV% = implied volatility.")
        else:
            st.warning("No options found within budget. Try increasing budget or selecting a different underlying.")

        # Candle chart
        st.markdown("#### Live 1-min chart")
        try:
            df_candles = get_candles_with_indicators(0, underlying=und)
            if not df_candles.empty:
                last60 = df_candles.tail(60)
                fig = go.Figure()
                fig.add_trace(go.Candlestick(
                    x=last60.index, open=last60["open"], high=last60["high"],
                    low=last60["low"], close=last60["close"], name="1min"
                ))
                if "EMA_9"  in last60.columns:
                    fig.add_trace(go.Scatter(x=last60.index, y=last60["EMA_9"],  name="EMA9",  line=dict(color="orange", width=1.5)))
                if "EMA_21" in last60.columns:
                    fig.add_trace(go.Scatter(x=last60.index, y=last60["EMA_21"], name="EMA21", line=dict(color="royalblue", width=1.5)))
                if "vwap"   in last60.columns:
                    fig.add_trace(go.Scatter(x=last60.index, y=last60["vwap"],   name="VWAP",  line=dict(color="magenta", width=1.5, dash="dot")))
                fig.update_layout(
                    height=320, margin=dict(l=0, r=0, t=10, b=0),
                    xaxis_rangeslider_visible=False,
                    legend=dict(orientation="h", y=1.02),
                    paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)"
                )
                st.plotly_chart(fig, use_container_width=True)

                trend = get_trend_signal(df_candles)
                t1, t2, t3, t4 = st.columns(4)
                t1.metric("Trend",      trend["trend"])
                t2.metric("Confidence", f"{trend['confidence']}%")
                t3.metric("RSI",        trend["rsi"])
                t4.metric("VWAP",       "Above" if trend["above_vwap"] else "Below")
            else:
                st.warning(f"No candle data available for {und}. Market may be closed or yfinance data unavailable.")
        except Exception as e:
            st.warning(f"Chart error: {e}")

    st.divider()

    # ── Phase 1 Chat ────────────────────────────────────────────────────
    st.markdown("#### Ask Claude for trade recommendation")

    for msg in st.session_state.phase1_msgs:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    qc1, qc2, qc3 = st.columns(3)
    if qc1.button("Which CE/PE to buy now?"):
        st.session_state.phase1_msgs.append({"role": "user", "content": f"Based on current data, which CE or PE should I buy for {st.session_state.underlying}? Budget ₹{st.session_state.budget}. Lot size is {LOT_SIZES.get(st.session_state.underlying, 50)} units."})
        st.rerun()
    if qc2.button("Analyse trend"):
        st.session_state.phase1_msgs.append({"role": "user", "content": f"Analyse the current trend for {st.session_state.underlying} and tell me if it's a good time to enter."})
        st.rerun()
    if qc3.button("Best strike selection"):
        st.session_state.phase1_msgs.append({"role": "user", "content": f"Which strike price is best for my ₹{st.session_state.budget} budget on {st.session_state.underlying}? Lot size = {LOT_SIZES.get(st.session_state.underlying, 50)} units."})
        st.rerun()

    if prompt := st.chat_input("Ask: which CE/PE to buy? best strike? trend analysis?"):
        st.session_state.phase1_msgs.append({"role": "user", "content": prompt})
        st.rerun()

    if st.session_state.phase1_msgs and st.session_state.phase1_msgs[-1]["role"] == "user":
        with st.chat_message("assistant"):
            with st.spinner("Analysing market data..."):
                und_now = st.session_state.underlying
                ctx = {
                    "mode":           "DEMO (yfinance delayed)" if not LIVE_MODE else "LIVE (Kite)",
                    "underlying":     und_now,
                    "lot_size":       LOT_SIZES.get(und_now, 50),
                    "strike_step":    ATM_STEPS.get(und_now, 50),
                    "budget_per_lot": st.session_state.budget,
                    "snapshot":       st.session_state.scan_snapshot,
                    "atm_options":    st.session_state.scan_options[:12],
                }
                try:
                    df_c = get_candles_with_indicators(0, underlying=und_now)
                    if not df_c.empty:
                        ctx["trend"] = get_trend_signal(df_c)
                        last = df_c.iloc[-1]
                        ctx["latest_candle"] = {
                            "close":      round(float(last["close"]), 2),
                            "is_bullish": bool(last["is_bullish"]),
                            "above_vwap": bool(last["above_vwap"]),
                            "ema_bullish":bool(last["ema_bullish"]),
                            "rsi":        round(float(last.get("RSI_14", 50)), 1),
                        }
                except Exception:
                    pass

                system = f"""You are an expert NSE intraday options trader assistant for Indian markets.
Help the user find the best CE or PE to buy right now for intraday trading.

IMPORTANT: Always end with — "This is for educational/research purposes. Not financial advice. Always use stop loss."

{SKILLS}

Current market context:
{json.dumps(ctx, indent=2, default=str)}

IST time: {datetime.now().strftime('%H:%M')} on {datetime.now().strftime('%A %d %B %Y')}

Guidelines:
- If DEMO mode: mention data is 15-min delayed but analysis logic is the same
- Always suggest specific strike + entry range + SL + target
- Use the correct lot size for the underlying from context
- Show total lot cost = LTP × lot_size
- Explain reasoning from trend + candle + indicator data
- Format key numbers clearly (use ₹ symbol)
- If time is outside 9:45–14:30 IST, warn about timing
- For FINNIFTY/MIDCPNIFTY: warn about liquidity concerns
"""
                reply = ask_claude(system, [
                    {"role": m["role"], "content": m["content"]}
                    for m in st.session_state.phase1_msgs
                ])
                st.markdown(reply)
                st.session_state.phase1_msgs.append({"role": "assistant", "content": reply})
                st.rerun()

    # ── Trade entry form ────────────────────────────────────────────────
    st.divider()
    st.markdown("#### Confirm your trade entry")
    st.caption("After you buy on Kite (or for paper trading), enter details below to start Phase 2 monitoring.")

    with st.form("trade_entry_form"):
        fc1, fc2, fc3 = st.columns(3)
        sym    = fc1.text_input("Symbol", placeholder="NIFTY25JAN2524500CE")
        und    = fc1.selectbox(
            "Underlying",
            ALL_UNDERLYINGS,
            key="trade_underlying",
            help="Select the index this option belongs to"
        )
        otype  = fc2.selectbox("CE or PE", ["CE", "PE"])
        strike = fc2.number_input("Strike price", value=24500.0, step=float(ATM_STEPS.get("NIFTY", 50)))
        eprice = fc3.number_input("Entry premium (₹)", value=80.0, step=0.5)
        lots   = fc3.number_input("Lots", value=1, min_value=1, max_value=10)
        tgt    = fc3.number_input("Target %", value=30, min_value=10, max_value=100)
        sl     = fc3.number_input("Stop loss %", value=20, min_value=5, max_value=50)

        # Show computed lot cost
        lot_size_selected = LOT_SIZES.get(und, 50)
        st.caption(f"Lot size for {und}: {lot_size_selected} units | Estimated lot cost: ₹{round(eprice * lot_size_selected, 0):,.0f}")

        submitted = st.form_submit_button("Start Phase 2 Monitoring →", use_container_width=True)
        if submitted and eprice > 0:
            st.session_state.active_trade = ActiveTrade(
                symbol=sym or f"{und}{otype}{int(strike)}",
                instrument_token=0,
                underlying=und,
                option_type=otype,
                strike=strike,
                entry_price=eprice,
                lot_size=lot_size_selected,
                lots=lots,
                entry_time=datetime.now().strftime("%H:%M"),
                target_pct=float(tgt),
                sl_pct=float(sl),
                is_active=True
            )
            st.session_state.monitor_on  = True
            st.session_state.phase2_msgs = []
            st.success(f"Monitoring started for {sym or und}. Switch to Phase 2 tab →")

# ══════════════════════════════════════════════════════════════════════════
# PHASE 2 — MONITOR & EXIT
# ══════════════════════════════════════════════════════════════════════════

with tab2:
    trade = st.session_state.active_trade

    if not trade.is_active:
        st.info("No active trade. Go to Phase 1 → fill in trade entry form → click 'Start Phase 2 Monitoring'.")
        st.stop()

    st.subheader(f"Monitoring: {trade.symbol}")
    st.caption(
        f"Entry: ₹{trade.entry_price} | {trade.underlying} {trade.option_type} {trade.strike} | "
        f"Lot: {trade.lot_size} units × {trade.lots} lots | "
        f"Entered: {trade.entry_time} | Target: +{trade.target_pct}% | SL: -{trade.sl_pct}%"
    )

    # ── Fetch live data ─────────────────────────────────────────────────
    df     = pd.DataFrame()
    trend  = {}
    exit_s = {}
    ltp    = trade.entry_price
    pnl    = 0.0
    pnl_rs = 0.0

    try:
        if LIVE_MODE:
            df = get_candles_with_indicators(trade.instrument_token)
        else:
            df = get_candles_with_indicators(0, underlying=trade.underlying)
            if not df.empty:
                opt_data = get_option_live_price(trade.strike, trade.option_type, trade.underlying)
                index_change_pct  = (df.iloc[-1]["close"] - df.iloc[0]["close"]) / df.iloc[0]["close"]
                option_multiplier = 5 if trade.option_type == "CE" else -5
                ltp = round(trade.entry_price * (1 + index_change_pct * option_multiplier), 1)
                ltp = max(ltp, 0.5)

        if not df.empty:
            trend  = get_trend_signal(df)
            exit_s = get_exit_signal(df, trade.entry_price, trade.target_pct, trade.sl_pct)
            if exit_s.get("ltp"):
                ltp = exit_s["ltp"]
            pnl    = round((ltp - trade.entry_price) / trade.entry_price * 100, 2)
            pnl_rs = round((ltp - trade.entry_price) * trade.lot_size * trade.lots, 2)

    except Exception as e:
        st.warning(f"Data fetch error: {e}. Retrying...")

    # ── Live metrics ────────────────────────────────────────────────────
    m1, m2, m3, m4, m5, m6 = st.columns(6)
    m1.metric("Entry",    f"₹{trade.entry_price}")
    m2.metric("LTP",      f"₹{ltp}",    f"{pnl}%",  delta_color="normal")
    m3.metric("P&L (₹)",  f"₹{pnl_rs}", delta_color="normal")
    m4.metric("Target",   f"₹{round(trade.entry_price * (1 + trade.target_pct / 100), 1)}")
    m5.metric("SL",       f"₹{round(trade.entry_price * (1 - trade.sl_pct / 100), 1)}")
    m6.metric("Trend",    trend.get("trend", "—"))

    # ── Exit signal banner ──────────────────────────────────────────────
    action = exit_s.get("action", "HOLD")
    reason = exit_s.get("reason", "Monitoring...")

    if action in ("EXIT_SL", "EXIT_TARGET", "EXIT_TIME"):
        st.error(f"EXIT NOW — {reason}")
    elif action == "EXIT_PATTERN":
        st.warning(f"EXIT SIGNAL — {reason}")
    elif action == "EXIT_PARTIAL":
        st.warning(f"PARTIAL EXIT — {reason}")
    else:
        st.success(f"HOLD — {reason}")

    # ── Candle chart ────────────────────────────────────────────────────
    if not df.empty:
        last45 = df.tail(45)
        fig2   = go.Figure()
        fig2.add_trace(go.Candlestick(
            x=last45.index, open=last45["open"], high=last45["high"],
            low=last45["low"], close=last45["close"], name="1min"
        ))
        if "EMA_9"  in last45.columns:
            fig2.add_trace(go.Scatter(x=last45.index, y=last45["EMA_9"],  name="EMA9",  line=dict(color="orange",    width=1.5)))
        if "EMA_21" in last45.columns:
            fig2.add_trace(go.Scatter(x=last45.index, y=last45["EMA_21"], name="EMA21", line=dict(color="royalblue", width=1.5)))
        if "vwap"   in last45.columns:
            fig2.add_trace(go.Scatter(x=last45.index, y=last45["vwap"],   name="VWAP",  line=dict(color="magenta",   width=1.5, dash="dot")))

        fig2.add_hline(y=trade.entry_price,
                       line_dash="dash", line_color="yellow",
                       annotation_text=f"Entry ₹{trade.entry_price}", annotation_position="left")
        fig2.add_hline(y=trade.entry_price * (1 + trade.target_pct / 100),
                       line_dash="dot", line_color="green",
                       annotation_text=f"Target +{trade.target_pct}%")
        fig2.add_hline(y=trade.entry_price * (1 - trade.sl_pct / 100),
                       line_dash="dot", line_color="red",
                       annotation_text=f"SL -{trade.sl_pct}%")

        fig2.update_layout(
            height=350, margin=dict(l=0, r=0, t=10, b=0),
            xaxis_rangeslider_visible=False,
            legend=dict(orientation="h", y=1.02),
            paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)"
        )
        st.plotly_chart(fig2, use_container_width=True)

        st.markdown("**Last 5 candles:**")
        pattern_cols = [c for c in ["open","high","low","close","is_bullish","is_doji",
                                     "is_engulfing_bull","is_engulfing_bear",
                                     "is_pinbar_bull","is_pinbar_bear","above_vwap"]
                        if c in df.columns]
        last5 = df.tail(5)[pattern_cols].copy()
        last5.index = last5.index.strftime("%H:%M")
        st.dataframe(last5, use_container_width=True)

    st.divider()

    # ── Phase 2 Chat ────────────────────────────────────────────────────
    st.markdown("#### Ask Claude for exit guidance")

    for msg in st.session_state.phase2_msgs:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    qa1, qa2, qa3 = st.columns(3)
    if qa1.button("Should I exit now?"):
        st.session_state.phase2_msgs.append({"role": "user", "content": "Should I exit this trade now? Analyse the current signals."})
        st.rerun()
    if qa2.button("Trail my SL"):
        st.session_state.phase2_msgs.append({"role": "user", "content": f"I'm at {pnl}% profit. How should I trail my stop loss?"})
        st.rerun()
    if qa3.button("Candle analysis"):
        st.session_state.phase2_msgs.append({"role": "user", "content": "What candle patterns do you see in the last 5 candles? What do they indicate?"})
        st.rerun()

    if prompt2 := st.chat_input("Ask: hold or exit? trail SL? what pattern is forming?"):
        st.session_state.phase2_msgs.append({"role": "user", "content": prompt2})
        st.rerun()

    if st.session_state.phase2_msgs and st.session_state.phase2_msgs[-1]["role"] == "user":
        with st.chat_message("assistant"):
            with st.spinner("Analysing trade..."):
                ctx2 = {
                    "mode": "DEMO" if not LIVE_MODE else "LIVE",
                    "trade": {
                        "symbol":      trade.symbol,
                        "underlying":  trade.underlying,
                        "type":        trade.option_type,
                        "strike":      trade.strike,
                        "lot_size":    trade.lot_size,
                        "lots":        trade.lots,
                        "entry_price": trade.entry_price,
                        "ltp":         ltp,
                        "pnl_pct":     pnl,
                        "pnl_rs":      pnl_rs,
                        "target_pct":  trade.target_pct,
                        "sl_pct":      trade.sl_pct,
                        "entry_time":  trade.entry_time,
                    },
                    "trend":       trend,
                    "exit_signal": exit_s,
                }
                if not df.empty:
                    ctx2["last_5_candles"] = df.tail(5)[pattern_cols].to_dict()

                system2 = f"""You are an expert intraday options exit advisor for NSE markets.
The user has an active trade. Give decisive, specific advice: HOLD, EXIT, or TRAIL SL.
Reference the actual candle patterns and indicator values you see in the data.
Always show the ₹ P&L impact of your recommendation.

{SKILLS}

Live trade context:
{json.dumps(ctx2, indent=2, default=str)}

IST time: {datetime.now().strftime('%H:%M')}

Remember: user has small capital (₹2000–5000 per lot). Capital preservation is priority.
End with a clear one-line ACTION: HOLD / EXIT NOW / TRAIL SL TO ₹XX
"""
                reply2 = ask_claude(system2, [
                    {"role": m["role"], "content": m["content"]}
                    for m in st.session_state.phase2_msgs
                ])
                st.markdown(reply2)
                st.session_state.phase2_msgs.append({"role": "assistant", "content": reply2})
                st.rerun()

    st.divider()

    col_close, col_refresh = st.columns([1, 3])
    if col_close.button("Close trade", type="primary"):
        st.session_state.active_trade = ActiveTrade()
        st.session_state.monitor_on   = False
        st.session_state.phase2_msgs  = []
        st.rerun()

    if st.session_state.monitor_on:
        col_refresh.caption("Auto-refreshing every 60 seconds...")
        time.sleep(60)
        st.rerun()