# Kalshi BTC 15-minute paper bot

Read-only prototype for an iPhone-friendly Streamlit dashboard. It reads:
- BTC/USD spot reference from Coinbase public API
- Open `KXBTC15M` markets and public order books from Kalshi

It does **not** connect to your Kalshi account, place orders, or use API credentials.

## Run locally
Requires Python 3.10+.

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
streamlit run app.py
```

## Open on iPhone
The app needs to run on a computer or hosted server. For remote iPhone access, deploy this folder to a private GitHub repository and use Streamlit Community Cloud, or use another trusted Python host. Then open the hosted app URL in Safari and use **Share → Add to Home Screen**.

Do not put Kalshi passwords, API private keys, or other secrets in this prototype or a public repository.

## Important limitations
- The app displays live public quotes but does not yet generate a statistically validated probability forecast.
- Coinbase spot is only a reference price; Kalshi settlement may use a specified benchmark/index and contract-specific rules.
- The paper ledger is held in Streamlit session state and may reset when the app restarts or the session expires.
- Paper fills are simplified and do not model queue position, fees, slippage, or partial fills.
- Kalshi's public order-book endpoint provides the current book, not historical book snapshots.

This is a research prototype, not investment advice.
