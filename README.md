# Future
Gavin's phone app for ten FAKE-MONEY AI share desks racing each other and SPY: https://gjd1281.github.io/Future/

- `index.html` - the app. Reads `desks.json` (all ten desks) and `data.json` (ideas and look-ahead text).
- `engine/engine.py` - rules for Old Faithful, the original desk (v5.0.2). Also used by the two news desks.
- `engine/league.py` - the other nine desks, the back-test figures and the app file builder.
- `engine/league_state.json` - the nine desks' books. Written by the daily run; don't edit by hand.

To roll back to the one-desk app: restore `index.html` from before 17 Dec 2026 (`data.json` is still updated daily).
Fake money only. Model output, not financial advice.
