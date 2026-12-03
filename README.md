# strkbtc-monitor

An independent, verifiable view of the bitcoin that backs **strkBTC** on Starknet.

strkBTC is backed 1:1 by BTC held by a five-member Federation in a Bitcoin
multisig. Nothing official publishes that reserve, the multisig rule, or how
the signers behave. All of it is on-chain, so this project reads it and shows it:

- **Reserve**: strkBTC total supply vs BTC in the Federation vault, hourly history
- **Multisig**: the k-of-n rule read from the vault's witness script, and a check
  that its keys are exactly the signer keys registered in the Starknet bridge
- **Signers**: deposits witnessed and delay from Bitcoin confirmation, per signer
- **Withdrawals**: pending requests and their age, time to pay, amounts received
- **Gap analysis**: where supply and reserve differ (e.g. miner fees paid by the vault)
- **Alerts** and an embeddable reserve **badge**

First snapshot (2026-11-29): 159.647 strkBTC, 159.647 BTC in a single P2WSH
3-of-5 vault whose keys match the 5 registered Starknet signers; 136 deposits,
42 withdrawals; the vault holds 28,684 sats less than supply.

Not affiliated with StarkWare, the Starknet Foundation or the Federation.

## How it works

`collector/collect.py` (Python 3 standard library only) reads:
- Starknet JSON-RPC: `total_supply`, bridge `get_quorum`, and the bridge events
  `DepositMinted`, `DepositWitnessed`, `WithdrawRequested`, `SignerRegistered`,
  `SignerRemoved`, `DepositQuorumSet` (from starkware-libs/strkBTC)
- Bitcoin Esplora (mempool.space, blockstream.info): the vault's transactions and balance

It keeps an incremental cache in `docs/data/state.json` and writes
`latest.json`, `history.json` and `badge.svg`. `docs/index.html` is a static
page that reads them. A GitHub Action runs the collector hourly and commits the
snapshot; GitHub Pages serves `docs/`. No server.

## Run locally

```sh
python3 -m unittest collector/test_collect.py
python3 collector/collect.py          # optional: STARKNET_RPC=https://...
python3 -m http.server -d docs 8000   # open http://localhost:8000
```

## Publish

```sh
bash setup/bootstrap.sh               # installs .github/workflows/collect.yml
```
Push to GitHub, then Settings → Pages → Deploy from branch `main`, folder `/docs`.
Optional repository secret `STARKNET_RPC` for a keyed endpoint.

## License

Apache-2.0
