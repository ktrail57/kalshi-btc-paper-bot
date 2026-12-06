import time
from datetime import datetime, timezone
import requests
import streamlit as st

KALSHI = "https://external-api.kalshi.com/trade-api/v2"
COINBASE = "https://api.coinbase.com/v2/prices/BTC-USD/spot"
SERIES = "KXBTC15M"

st.set_page_config(page_title="BTC 15m Paper Bot", page_icon="₿", layout="centered")
st.title("₿ Kalshi BTC 15-minute paper bot")
st.caption("Read-only market data · Paper trading only · No order placement")

@st.cache_data(ttl=15, show_spinner=False)
def get_json(url, params=None):
    r = requests.get(
        url,
        params=params,
        timeout=20,
        headers={"User-Agent": "BTC-Paper-Research/1.0"}
    )
    r.raise_for_status()
    return r.json()

def money(v):
    try: return f"${float(v):,.2f}"
    except (TypeError, ValueError): return "—"

def cents(v):
    try: return f"{float(v)*100:.0f}¢" if float(v) <= 1 else f"{float(v):.0f}¢"
    except (TypeError, ValueError): return "—"

@st.cache_data(ttl=8)
def fetch_spot():
    data = get_json(COINBASE)
    return float(data["data"]["amount"])

@st.cache_data(ttl=8)
def fetch_markets():
    data = get_json(f"{KALSHI}/markets", {"series_ticker": SERIES, "status":"open", "limit":100})
    return data.get("markets", [])

@st.cache_data(ttl=5)
def fetch_book(ticker):
    return get_json(f"{KALSHI}/markets/{ticker}/orderbook")

def parse_levels(book, key):
    ob = book.get("orderbook_fp") or book.get("orderbook") or book
    levels = ob.get(key, [])
    out = []
    for level in levels:
        if isinstance(level, dict):
            price = level.get("price") or level.get("price_dollars")
            qty = level.get("quantity") or level.get("count") or level.get("size")
        else:
            price, qty = level[0], level[1]
        try: out.append((float(price), float(qty)))
        except (TypeError, ValueError): pass
    return sorted(out, key=lambda x:x[0], reverse=True)

def get_quote(book):
    yes = parse_levels(book, "yes_dollars")
    no = parse_levels(book, "no_dollars")
    if not yes: yes = parse_levels(book, "yes")
    if not no: no = parse_levels(book, "no")
    yes_bid = yes[0][0] if yes else None
    no_bid = no[0][0] if no else None
    # In a binary book, best YES ask is 1 - best NO bid.
    yes_ask = 1-no_bid if no_bid is not None else None
    return yes_bid, yes_ask, yes, no

def as_dollars(v):
    if v is None: return None
    x=float(v)
    return x/100 if x > 1 else x

def choose_market(markets):
    now = datetime.now(timezone.utc)
    candidates=[]
    for m in markets:
        close = m.get("close_time") or m.get("expiration_time")
        try:
            dt=datetime.fromisoformat(close.replace("Z","+00:00"))
            if dt >= now: candidates.append((dt,m))
        except Exception: candidates.append((now,m))
    if not candidates: return None
    return sorted(candidates,key=lambda x:x[0])[0][1]

st.sidebar.header("Paper account")
if "cash" not in st.session_state: st.session_state.cash=50.0
if "trades" not in st.session_state: st.session_state.trades=[]
st.sidebar.metric("Available cash", money(st.session_state.cash))
st.sidebar.caption("Starting balance: $50.00")
refresh=st.sidebar.selectbox("Refresh interval", [5,10,15,30], index=2)
st.sidebar.caption("Keep this page open for periodic refreshes.")

try:
    spot=fetch_spot()
    markets=fetch_markets()
    market=choose_market(markets)
    st.metric("BTC spot (Coinbase)", money(spot))
    st.caption("Spot price is a reference feed, not Kalshi's settlement index.")
    if not market:
        st.warning("No open KXBTC15M market was returned. Try refreshing shortly.")
    else:
        ticker=market.get("ticker","")
        st.subheader("Current Kalshi contract")
        st.write(market.get("title") or ticker)
        st.caption(f"Ticker: {ticker}")
        cols=st.columns(3)
        cols[0].metric("YES bid", cents(as_dollars(market.get("yes_bid_dollars", market.get("yes_bid")))))
        cols[1].metric("NO bid", cents(as_dollars(market.get("no_bid_dollars", market.get("no_bid")))))
        cols[2].metric("Last price", cents(as_dollars(market.get("last_price_dollars", market.get("last_price")))))
        st.caption(f"Closes: {market.get('close_time','—')}")
        book=fetch_book(ticker)
        yb,ya,yes_levels,no_levels=get_quote(book)
        c1,c2,c3=st.columns(3)
        c1.metric("Best YES bid", cents(yb))
        c2.metric("Implied YES ask", cents(ya))
        spread=(ya-yb)*100 if ya is not None and yb is not None else None
        c3.metric("YES spread", f"{spread:.1f}¢" if spread is not None else "—")
        st.info("Market feed connected. This version displays live quotes; it does not yet make a calibrated prediction. A quote alone is not a trade signal.")
        st.subheader("Paper trade")
        side=st.radio("Contract side", ["YES","NO"], horizontal=True)
        price_default=ya if side=="YES" else (1-yb if yb is not None else None)
        if price_default is None:
            st.warning("No usable offer is available in the current order book.")
        else:
            entry=st.number_input("Estimated entry price (dollars per contract)", min_value=0.01, max_value=0.99, value=float(round(price_default,2)), step=0.01)
            qty=st.number_input("Contracts", min_value=1, max_value=20, value=1, step=1)
            cost=entry*qty
            st.write(f"Estimated cost: **{money(cost)}** · Gross payout if correct: **{money(qty)}**")
            if st.button("Record paper trade", disabled=cost>st.session_state.cash):
                st.session_state.cash=round(st.session_state.cash-cost,2)
                st.session_state.trades.insert(0, {"time":datetime.now().strftime("%Y-%m-%d %H:%M:%S"),"ticker":ticker,"side":side,"price":entry,"qty":qty,"cost":cost,"status":"OPEN"})
                st.success("Paper position recorded. Settle it manually after the market resolves.")
    st.caption(f"Last refresh: {datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')}")
except requests.RequestException as e:
    st.error(f"Could not retrieve a live data feed: {e}")
    st.caption("The public API may be temporarily unavailable or rate-limited. No trade was placed.")
except Exception as e:
    st.error(f"Data parsing issue: {e}")
    st.caption("No trade was placed. The market response may have changed.")

st.divider()
st.subheader("Paper trade log")
if not st.session_state.trades:
    st.caption("No paper positions recorded yet.")
else:
    for i,t in enumerate(st.session_state.trades):
        with st.container(border=True):
            st.write(f"**{t['side']} · {t['qty']} contracts** — {t['ticker']}")
            st.caption(f"{t['time']} · Entry {t['price']:.2f} · Cost {money(t['cost'])} · {t['status']}")
            if t["status"]=="OPEN":
                a,b=st.columns(2)
                if a.button("Settle as WIN", key=f"win{i}"):
                    st.session_state.cash=round(st.session_state.cash+t["qty"],2)
                    t["status"]="WIN"
                    st.rerun()
                if b.button("Settle as LOSS", key=f"loss{i}"):
                    t["status"]="LOSS"
                    st.rerun()

st.caption("Important: simulated fills use your entered price and do not model queue position, fees, slippage, or partial fills. A WIN returns $1 per contract; a LOSS returns $0. This is a research prototype, not investment advice.")
time.sleep(0.1)
st.markdown(f'<meta http-equiv="refresh" content="{refresh}">', unsafe_allow_html=True)
