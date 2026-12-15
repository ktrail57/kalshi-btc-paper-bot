import math
import statistics
from datetime import datetime, timedelta, timezone
import requests
import streamlit as st

KALSHI = 'https://external-api.kalshi.com/trade-api/v2'
COINBASE = 'https://api.exchange.coinbase.com'
ASSETS = ['BTC','ETH','SOL','XRP','DOGE','BNB','HYPE','NEAR','ZEC']
st.set_page_config(page_title='Multi-Crypto 15m Research Bot', layout='wide')
st.title('Kalshi multi-crypto 15-minute research bot')
st.warning('Paper trading only. Technical signals are not calibrated win probabilities. Coinbase prices may differ from the Kalshi settlement index.')

def get_json(url, params=None):
    r = requests.get(url, params=params, timeout=12, headers={'User-Agent':'CryptoResearch/2.0'})
    r.raise_for_status()
    return r.json()

@st.cache_data(ttl=20, show_spinner=False)
def candles(symbol):
    end = datetime.now(timezone.utc).replace(second=0,microsecond=0)
    data = get_json(f'{COINBASE}/products/{symbol}-USD/candles', {'granularity':60,'start':(end-timedelta(minutes=299)).isoformat(),'end':end.isoformat()})
    return sorted([r for r in data if r[0]+60 <= end.timestamp()])

@st.cache_data(ttl=10, show_spinner=False)
def market(symbol):
    rows = get_json(f'{KALSHI}/markets', {'series_ticker':f'KX{symbol}15M','status':'open','limit':100}).get('markets',[])
    now = datetime.now(timezone.utc)
    valid = []
    for m in rows:
        try:
            t = datetime.fromisoformat(m['close_time'].replace('Z','+00:00'))
            if t > now: valid.append((t,m))
        except (KeyError,ValueError,TypeError): pass
    return min(valid,key=lambda x:x[0])[1] if valid else None

@st.cache_data(ttl=5, show_spinner=False)
def quotes(ticker):
    b = get_json(f'{KALSHI}/markets/{ticker}/orderbook')
    book = b.get('orderbook_fp') or b.get('orderbook') or b
    def bid(side):
        key = side+'_dollars' if side+'_dollars' in book else side
        values=[]
        for level in book.get(key,[]) or []:
            try:
                p=float(level[0]) / (1 if key.endswith('_dollars') else 100)
                if 0 < p < 1: values.append(p)
            except (ValueError,TypeError,IndexError): pass
        return max(values,default=None)
    y,n=bid('yes'),bid('no')
    return y, round(1-n,4) if n is not None else None,n,round(1-y,4) if y is not None else None

def signal(rows):
    if len(rows)<16: return None
    rows=rows[-16:]
    if any(b[0]-a[0]!=60 for a,b in zip(rows,rows[1:])): return None
    c=[float(r[4]) for r in rows]
    if min(c)<=0: return None
    v=[float(r[5]) for r in rows]
    m=[100*(c[-1]/c[-1-k]-1) for k in (1,5,15)]
    d=[b-a for a,b in zip(c[-15:],c[-14:])]
    gain=sum(max(x,0) for x in d); loss=sum(max(-x,0) for x in d)
    rsi=100*gain/(gain+loss) if gain+loss else 50
    clamp=lambda x:max(-1,min(1,x))
    score=sum(w*clamp(x) for w,x in zip([.2,.35,.3,.15],[m[0]/.12,m[1]/.30,m[2]/.60,(rsi-50)/25]))
    direction='Bullish' if score>=.18 else 'Bearish' if score<=-.18 else 'Neutral'
    vol=statistics.pstdev([100*(b/a-1) for a,b in zip(c,c[1:])])
    return dict(price=c[-1],direction=direction,score=score,m=m,rsi=rsi,vol=vol,volume=v[-1]/statistics.mean(v[:-1]) if sum(v[:-1]) else None)

def backtest(rows):
    wins=losses=0
    for i in range(15,len(rows)-15,15):
        s=signal(rows[:i+1])
        if not s or s['direction']=='Neutral' or rows[i+15][0]-rows[i][0]!=900: continue
        delta=rows[i+15][4]-rows[i][4]
        if not delta: continue
        if (delta>0)==(s['direction']=='Bullish'): wins+=1
        else: losses+=1
    return wins,losses

def cents(p): return '—' if p is None else f'{p*100:.1f}¢'

if 'cash' not in st.session_state: st.session_state.cash=50.0
if 'trades' not in st.session_state: st.session_state.trades=[]
st.sidebar.metric('Paper cash',f'${st.session_state.cash:.2f}')
selected=st.sidebar.multiselect('Cryptocurrencies',ASSETS,default=['BTC','ETH','SOL'])
refresh=st.sidebar.selectbox('Refresh seconds',[10,15,30,60],index=1)

@st.fragment(run_every=refresh)
def dashboard():
    for symbol in selected:
        with st.container(border=True):
            st.subheader(symbol)
            try:
                rows=candles(symbol); s=signal(rows)
                if s:
                    st.metric('Reference price (last completed minute)',f"${s['price']:,.4f}")
                    st.metric('Direction',s['direction'])
                    st.metric('Signal strength (not probability)',f"{abs(s['score'])*100:.0f}/100")
                    st.caption('Momentum 1m / 5m / 15m: '+' / '.join(f'{x:+.3f}%' for x in s['m']))
                    st.caption(f"RSI {s['rsi']:.1f} | Minute-return volatility {s['vol']:.4f}%")
                    if s['volume'] is not None: st.caption(f"Volume vs average: {s['volume']:.2f}x")
                else: st.info('Insufficient continuous candle data.')
                w,l=backtest(rows)
                st.metric('Historical direction accuracy',f'{100*w/(w+l):.1f}%' if w+l else 'Not enough data')
                st.caption(f'Correct: {w} | Incorrect: {l}. Recent five-hour sample only; not Kalshi contract accuracy.')
            except Exception as e: st.warning(f'Price feed unavailable: {e}')
            try:
                m=market(symbol)
                if not m:
                    st.info('No open contract returned.'); continue
                ticker=m['ticker']; st.write(m.get('title',ticker)); st.caption(f"{ticker} | Closes {m.get('close_time','—')}")
                yb,ya,nb,na=quotes(ticker)
                cols=st.columns(2)
                cols[0].metric('YES ask',cents(ya)); cols[1].metric('NO ask',cents(na))
                st.caption(f'YES bid {cents(yb)} | NO bid {cents(nb)}')
                side=st.radio('Paper side',['YES','NO'],horizontal=True,key=f'side_{ticker}')
                price=ya if side=='YES' else na
                if price is None or not .01<=price<=.99:
                    st.info('No offer within the supported 1–99 cent range.'); continue
                entry=st.number_input('Paper entry price ($)',min_value=.01,max_value=.99,value=max(.01,min(.99,round(price,2))),step=.01,key=f'entry_{ticker}_{side}')
                qty=st.number_input('Contracts',1,20,1,key=f'qty_{ticker}_{side}')
                cost=round(entry*qty,2)
                st.write(f'Cost ${cost:.2f} | Gross profit if correct ${qty-cost:.2f} before fees')
                if st.button('Record paper position',key=f'record_{ticker}_{side}',disabled=cost>st.session_state.cash):
                    st.session_state.cash=round(st.session_state.cash-cost,2)
                    st.session_state.trades.insert(0,dict(ticker=ticker,side=side,qty=qty,cost=cost,status='OPEN'))
                    st.rerun()
            except Exception as e: st.warning(f'Contract feed unavailable: {e}')
    st.subheader('Paper trade log')
    for i,t in enumerate(st.session_state.trades):
        st.write(f"{t['ticker']} | {t['side']} | {t['qty']} | {t['status']}")
        if t['status']=='OPEN':
            a,b=st.columns(2)
            if a.button('Settle WIN',key=f'w{i}'):
                t['status']='WIN'; st.session_state.cash+=t['qty']; st.rerun()
            if b.button('Settle LOSS',key=f'l{i}'):
                t['status']='LOSS'; st.rerun()
    st.caption('Paper records are session-only. No fees or slippage modeled. Verify contract settlement manually.')
    st.caption('Updated '+datetime.now(timezone.utc).strftime('%H:%M:%S UTC'))

dashboard()
