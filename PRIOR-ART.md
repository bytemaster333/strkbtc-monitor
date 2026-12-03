# Prior art (checked 2026-11-29)

Question: does anyone publish strkBTC backing (supply vs BTC held by the
Federation multisig), signer behaviour or pending redemptions?

| Where | Result |
|---|---|
| strkbtc.starknet.io, strkBTC launch post, Federation post, SNIP-38 | No reserve view, no published threshold or custody address. SNIP-38 lists monitoring the multisig as an internal Federation duty. |
| Staking Rewards, L2BEAT/ethbeat | "Backed 1:1" claim only; L2BEAT tracks strkBTC inside the STRK20 pool, not bridge custody. |
| Wrapped-BTC reserve trackers (CoinGlass, Spark, Glassnode) | Cover WBTC, cbBTC, tBTC; not strkBTC. |
| GitHub code search for bridge events (`DepositWitnessed`, `witness_deposit`) | Only starkware-libs/strkBTC itself. |
| STRK20 Private Sprint registry (206 projects) | Only strkBTC entry is Lumen (private BTC wallet). |
| Web search incl. indexed X posts: "strkBTC proof of reserve", "strkBTC multisig federation transparency tracker" | Nothing. |
| Adjacent, not competing | zkpoor (bitcoin++ Istanbul 2025, generic STARK proof-of-reserve), DFINITY ckBTC dashboard (same pattern on ICP), Chainlink hackathon reserve monitors (generic). |

Not checked directly (tools unreachable): Dune search UI, X search UI,
DoraHacks/Devpost galleries. Re-check before applying.
