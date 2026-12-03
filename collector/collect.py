#!/usr/bin/env python3
"""strkbtc-monitor collector.

Reads public data only (a Starknet JSON-RPC node and a Bitcoin Esplora API),
keeps an incremental cache, and writes:

  docs/data/latest.json   everything the site shows
  docs/data/history.json  hourly supply / reserve points
  docs/data/badge.svg     embeddable reserve badge
  docs/data/state.json    cache (events, block times, BTC txs)

Python 3.9+ stdlib only. Run: python3 collector/collect.py
"""
import json, math, os, statistics, sys, time, urllib.error, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "docs", "data")

TOKEN = "0x0787150e306e6eae6e3f79dea881770e8bbff2c1b8eb490f969669ee945b3135"
BRIDGE = "0x6401e25e7765e7b9c15fb990bb8533e4bb14c7fed06579e6bbe456e511de4a1"
DECIMALS = 8
START_BLOCK = 8325613  # 2026-04-01, before the strkBTC launch

# starknet_keccak selectors of the names in starkware-libs/strkBTC
SEL = {
    "total_supply": "0x1557182e4359a1f0c6301278e8f5b35a776ab58d39892581e357578fb287836",
    "get_quorum": "0x2f3e6dbd63739a7777254dfec44bc0031d0d00d2594cc45fe4a525e680ce981",
    "get_min_withdraw_amount": "0x5a06faa93f821e99adbf3e18d09da3eceacb74ff56beaf57520d4214da7af8",
}
EV = {
    "DepositMinted": "0x2d910bc69ee95bb160e1a825965f05ee321548be507e4deb501d65ba9c40cfe",
    "DepositWitnessed": "0x386f5ca7e82de35428da1ec2eee15d33d97dca00f66d8a00bcb14a790b86ea7",
    "WithdrawRequested": "0x1ec6aee8ee4b253538ac1cba2198c3faecbf49f845311f6641c88a746efd4ab",
    "SignerRegistered": "0x2d95a1a304dac27624efcc51100900d3861aec350f8d97f4b38c4b2d25f4386",
    "SignerRemoved": "0x2627fa7cdec2db817ac1a12af8a65561e30994bbdccb75b23ceec377bc9c939",
    "DepositQuorumSet": "0x3b32ab82580afb8bbbc6d5cecd349e3a93a9aeb26fe8d7344759874ac43de4e",
}

RPCS = [u for u in [os.environ.get("STARKNET_RPC")] if u] + [
    "https://starknet-rpc.publicnode.com",
    "https://starknet.drpc.org",
    "https://rpc.starknet.lava.build",
    "https://api.zan.top/public/starknet-mainnet",
    "https://api.cartridge.gg/x/starknet/mainnet",
]
BTC_APIS = [u for u in [os.environ.get("BTC_API")] if u] + ["https://mempool.space/api", "https://blockstream.info/api"]

# alert thresholds
PENDING_WITHDRAW_HOURS = 12
UNMINTED_DEPOSIT_HOURS = 6
MIN_RESERVE_RATIO = 0.9999
RECENT_HOURS = 48  # older anomalies are reported as history, not live alerts


# ---------------------------------------------------------------- transport

def http(url, body=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"content-type": "application/json", "user-agent": "strkbtc-monitor"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


_rpc = None


def rpc(method, params):
    global _rpc
    errors = []
    for url in ([_rpc] if _rpc else []) + [u for u in RPCS if u != _rpc]:
        for attempt in range(2):
            try:
                r = http(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=90)
                if "error" in r:
                    raise RuntimeError(r["error"])
                _rpc = url
                return r["result"]
            except (urllib.error.URLError, RuntimeError, TimeoutError, OSError, ValueError) as e:
                errors.append(f"{url}: {e}")
                time.sleep(1 + attempt)
    raise RuntimeError(f"{method} failed: " + " | ".join(errors[-4:]))


def rpc_batch(method, params_list, size=50):
    """JSON-RPC batch with fallback to single calls; returns results in order."""
    global _rpc
    out = []
    for i in range(0, len(params_list), size):
        chunk = params_list[i:i + size]
        body = [{"jsonrpc": "2.0", "id": j, "method": method, "params": p} for j, p in enumerate(chunk)]
        res = None
        for url in ([_rpc] if _rpc else []) + [u for u in RPCS if u != _rpc]:
            try:
                r = http(url, body, timeout=90)
                if isinstance(r, list) and all("result" in x for x in r):
                    res = [x["result"] for x in sorted(r, key=lambda x: x["id"])]
                    _rpc = url
                    break
            except (urllib.error.URLError, TimeoutError, OSError, ValueError):
                continue
        if res is None:  # endpoint without batch support
            res = [rpc(method, p) for p in chunk]
        out += res
        log(f"    {method}: {len(out)}/{len(params_list)}")
    return out


def log(msg):
    print(msg, flush=True)


def btc(path):
    errors = []
    for base in BTC_APIS:
        for attempt in range(2):
            try:
                return http(base + path, timeout=20)
            except Exception as e:
                errors.append(f"{base}: {e}")
                time.sleep(1 + attempt)
    raise RuntimeError("; ".join(errors[-4:]))


def call(addr, sel):
    return rpc("starknet_call", {"request": {"contract_address": addr, "entry_point_selector": sel, "calldata": []}, "block_id": "latest"})


# ---------------------------------------------------------------- decoding

def u256(lo, hi):
    return int(lo, 16) + (int(hi, 16) << 128)


def bytearray_at(felts, i):
    """Decode a Cairo ByteArray starting at felts[i]; returns (str, next_index)."""
    n = int(felts[i], 16)
    out = b""
    for k in range(n):
        out += int(felts[i + 1 + k], 16).to_bytes(31, "big")
    pend, plen = int(felts[i + 1 + n], 16), int(felts[i + 2 + n], 16)
    if plen:
        out += pend.to_bytes(plen, "big")
    return out.decode("ascii", "replace"), i + 3 + n


def decode(name, e):
    """Normalize a raw Starknet event into a small dict."""
    k, d = e["keys"], e["data"]
    out = {"block": e["block_number"], "tx": e["transaction_hash"]}
    if name in ("DepositMinted", "DepositWitnessed"):
        txid, j = bytearray_at(k, 1)
        out.update(btc_txid=txid, vout=int(d[0], 16), amount=u256(d[1], d[2]), destination=k[j])
        if name == "DepositWitnessed":
            out["signer"] = k[j + 1]
    elif name == "WithdrawRequested":
        dest, _ = bytearray_at(k, 2)
        out.update(caller=k[1], btc_destination=dest, amount=u256(d[0], d[1]))
    elif name in ("SignerRegistered", "SignerRemoved"):
        pk, _ = bytearray_at(k, 2)
        out.update(signer=k[1], btc_public_key=pk.lower().removeprefix("0x"))
        if name == "SignerRemoved":
            out["revoked"] = int(d[0], 16) == 1
    elif name == "DepositQuorumSet":
        out.update(old=int(d[0], 16), new=int(d[1], 16))
    return out


def summarize_btc_tx(t, vault):
    """Keep only what the analysis needs from an Esplora transaction."""
    st = t.get("status") or {}
    ins = [{"addr": (v.get("prevout") or {}).get("scriptpubkey_address"), "value": (v.get("prevout") or {}).get("value", 0),
            "witness_script": v.get("inner_witnessscript_asm")} for v in t["vin"]]
    outs = [{"addr": o.get("scriptpubkey_address"), "value": o["value"], "n": n} for n, o in enumerate(t["vout"])]
    return {
        "txid": t["txid"], "confirmed": bool(st.get("confirmed")), "block_time": st.get("block_time"),
        "block_height": st.get("block_height"), "fee": t.get("fee", 0),
        "from_vault": sum(i["value"] for i in ins if i["addr"] == vault),
        "ins": ins, "outs": outs,
    }


def parse_multisig(asm):
    ws = (asm or "").split()
    if len(ws) < 4 or ws[-1] != "OP_CHECKMULTISIG":
        return None
    keys = [w.lower() for w in ws if len(w) in (66, 130)]
    return {"k": int(ws[0].replace("OP_PUSHNUM_", "")), "n": int(ws[-2].replace("OP_PUSHNUM_", "")), "keys": keys}


# ---------------------------------------------------------------- collection

def load_state():
    p = os.path.join(DATA, "state.json")
    if os.path.exists(p):
        with open(p) as f:
            return json.load(f)
    return {"last_block": START_BLOCK - 1, "events": {k: [] for k in EV}, "block_ts": {}, "btc_txs": {}, "vault": None}


def scan_events(state):
    head = rpc("starknet_blockNumber", [])
    frm = state["last_block"] + 1
    log(f"[2] Starknet events, blocks {frm}..{head}")
    for name, key in EV.items():
        token = None
        before = len(state["events"][name])
        while frm <= head:
            f = {"from_block": {"block_number": frm}, "to_block": {"block_number": head}, "address": BRIDGE,
                 "keys": [[key]], "chunk_size": 500}
            if token:
                f["continuation_token"] = token
            r = rpc("starknet_getEvents", {"filter": f})
            state["events"][name] += [decode(name, e) for e in r["events"]]
            token = r.get("continuation_token")
            if not token:
                break
        log(f"    {name}: +{len(state['events'][name]) - before}")
    state["last_block"] = head
    write("state.json", state)  # checkpoint
    blocks = sorted({str(e["block"]) for evs in state["events"].values() for e in evs} - set(state["block_ts"]), key=int)
    log(f"[3] block timestamps for {len(blocks)} blocks")
    for i in range(0, len(blocks), 200):
        part = blocks[i:i + 200]
        res = rpc_batch("starknet_getBlockWithTxHashes", [{"block_id": {"block_number": int(b)}} for b in part])
        for b, r in zip(part, res):
            state["block_ts"][b] = r["timestamp"]
        write("state.json", state)  # checkpoint
    return head


def scan_btc(state):
    log("[4] Bitcoin vault history")
    if not state["vault"]:
        dep = state["events"]["DepositMinted"][0]
        t = btc(f"/tx/{dep['btc_txid']}")
        state["vault"] = t["vout"][dep["vout"]]["scriptpubkey_address"]
    vault, known, last = state["vault"], state["btc_txs"], None
    while True:
        txs = btc(f"/address/{vault}/txs" + (f"/chain/{last}" if last else ""))
        txs = [t for t in txs if (t.get("status") or {}).get("confirmed")]
        if not txs:
            break
        stop = False
        for t in txs:
            if t["txid"] in known:
                stop = True
                break
            known[t["txid"]] = summarize_btc_tx(t, vault)
        if stop or len(txs) < 25:
            break
        last = txs[-1]["txid"]
        log(f"    {len(known)} vault transactions")
        time.sleep(0.3)
    stats = btc(f"/address/{vault}")["chain_stats"]
    return stats["funded_txo_sum"] - stats["spent_txo_sum"]


# ---------------------------------------------------------------- analysis (pure)

def analyze(state, supply, held, quorum, min_withdraw, now):
    ev, ts, txs, vault = state["events"], state["block_ts"], state["btc_txs"], state["vault"]
    t_of = lambda e: ts.get(str(e["block"]))
    alerts = []

    # reserve
    ratio = held / supply if supply else None
    reserve = {"supply": supply, "held": held, "shortfall": supply - held, "ratio": ratio}
    if ratio is not None and ratio < MIN_RESERVE_RATIO:
        alerts.append({"level": "high", "text": f"BTC held is {ratio * 100:.4f}% of strkBTC supply"})

    # signers: registered minus removed, and multisig keys from any vault spend
    removed = {e["signer"] for e in ev["SignerRemoved"]}
    signers = {e["signer"]: e["btc_public_key"] for e in ev["SignerRegistered"] if e["signer"] not in removed}
    ms = None
    for t in txs.values():
        for i in t["ins"]:
            if i["addr"] == vault and i.get("witness_script"):
                ms = parse_multisig(i["witness_script"])
                break
        if ms:
            break
    multisig = None
    if ms:
        multisig = {"k": ms["k"], "n": ms["n"], "keys": ms["keys"],
                    "keys_match_registered_signers": sorted(ms["keys"]) == sorted(signers.values())}
        if not multisig["keys_match_registered_signers"]:
            alerts.append({"level": "high", "text": "Bitcoin multisig keys differ from the signers registered on Starknet"})

    # deposits and per-signer witness latency (from BTC confirmation)
    minted = {(e["btc_txid"], e["vout"]): e for e in ev["DepositMinted"]}
    per_signer = {s: [] for s in signers}
    witnessed = {s: 0 for s in signers}
    for w in ev["DepositWitnessed"]:
        bt = (txs.get(w["btc_txid"]) or {}).get("block_time")
        if w["signer"] in witnessed:
            witnessed[w["signer"]] += 1
        if bt and t_of(w) and w["signer"] in per_signer:
            per_signer[w["signer"]].append((t_of(w) - bt) / 60)
    signer_rows = []
    for s, pk in signers.items():
        lat = per_signer[s]
        signer_rows.append({
            "starknet_address": s, "btc_public_key": pk, "witnessed": witnessed[s], "of": len(minted),
            "median_minutes": round(statistics.median(lat), 1) if lat else None,
            "p90_minutes": round(sorted(lat)[max(0, math.ceil(0.9 * len(lat)) - 1)], 1) if lat else None,
        })

    # BTC sent to the vault but not (yet) minted
    unminted = []
    for t in txs.values():
        if t["from_vault"]:
            continue
        for o in t["outs"]:
            if o["addr"] == vault and (t["txid"], o["n"]) not in minted:
                age_h = (now - (t["block_time"] or now)) / 3600
                unminted.append({"btc_txid": t["txid"], "vout": o["n"], "amount": o["value"], "age_hours": round(age_h, 1),
                                 "time": t["block_time"], "senders": sorted({i["addr"] for i in t["ins"] if i["addr"]})})
                if UNMINTED_DEPOSIT_HOURS < age_h < RECENT_HOURS:
                    alerts.append({"level": "medium", "text": f"{o['value'] / 1e8:.8f} BTC deposited {age_h:.0f}h ago is not minted"})

    # withdrawals: match each request to a vault payout output to the same address
    payouts = []
    for t in txs.values():
        if t["from_vault"]:
            for o in t["outs"]:
                if o["addr"] != vault:
                    payouts.append({"txid": t["txid"], "n": o["n"], "addr": o["addr"], "value": o["value"],
                                    "time": t["block_time"], "fee": t["fee"], "used": False})
    payouts.sort(key=lambda p: p["time"] or 0)
    paid, pending = [], []
    for r in sorted(ev["WithdrawRequested"], key=lambda e: t_of(e) or 0):
        rt = t_of(r) or 0
        m = next((p for p in payouts if not p["used"] and p["addr"] == r["btc_destination"] and (p["time"] or 0) >= rt - 600), None)
        if m:
            m["used"] = True
            paid.append({"amount": r["amount"], "received": m["value"], "btc_txid": m["txid"], "destination": r["btc_destination"],
                         "requested_at": rt, "paid_at": m["time"], "hours": round(((m["time"] or rt) - rt) / 3600, 2)})
        else:
            age_h = (now - rt) / 3600
            pending.append({"amount": r["amount"], "destination": r["btc_destination"], "requested_at": rt, "age_hours": round(age_h, 1)})
            if age_h > PENDING_WITHDRAW_HOURS:
                alerts.append({"level": "medium", "text": f"withdrawal of {r['amount'] / 1e8:.8f} BTC pending for {age_h:.0f}h"})

    # vault outflows with no Starknet withdrawal behind them
    unrequested = [{"btc_txid": p["txid"], "destination": p["addr"], "amount": p["value"], "time": p["time"]}
                   for p in payouts if not p["used"]]
    for u in unrequested:
        if now - (u["time"] or 0) < RECENT_HOURS * 3600:
            alerts.append({"level": "high", "text": f"{u['amount'] / 1e8:.8f} BTC left the vault without a withdrawal request on Starknet"})

    # who pays Bitcoin fees: vault inputs vs external fee inputs added by the signers
    vault_fees = sum(t["fee"] for t in txs.values() if t["from_vault"] and all(i["addr"] == vault for i in t["ins"]))
    fee_wallets = {}
    for t in txs.values():
        if t["from_vault"]:
            for i in t["ins"]:
                if i["addr"] != vault:
                    fee_wallets[i["addr"]] = fee_wallets.get(i["addr"], 0) + i["value"]
    user_diff = sum(p["amount"] - p["received"] for p in paid)
    hours = [p["hours"] for p in paid]

    # reserve timeline reconstructed from both chains (every change point since launch)
    pts = []
    for t in txs.values():
        d = sum(o["value"] for o in t["outs"] if o["addr"] == vault) - t["from_vault"]
        if d:
            pts.append((t["block_time"] or 0, d, 0))
    for e in ev["DepositMinted"]:
        pts.append((t_of(e) or 0, 0, e["amount"]))
    for e in ev["WithdrawRequested"]:
        pts.append((t_of(e) or 0, 0, -e["amount"]))
    timeline, h_, s_ = [], 0, 0
    for tm, dh, ds in sorted(pts):
        h_, s_ = h_ + dh, s_ + ds
        if timeline and timeline[-1]["t"] == tm:
            timeline[-1].update(held=h_, supply=s_)
        else:
            timeline.append({"t": tm, "held": h_, "supply": s_})
    low = min((p for p in timeline if p["supply"] > 0), key=lambda p: p["held"] / p["supply"], default=None)
    below = [p for p in timeline if p["supply"] > 0 and p["held"] / p["supply"] < MIN_RESERVE_RATIO]
    episodes, cur = [], None
    for p in timeline:
        bad = p["supply"] > 0 and p["held"] / p["supply"] < 0.99
        if bad and not cur:
            cur = {"from": p["t"], "min_ratio": p["held"] / p["supply"]}
        elif bad:
            cur["min_ratio"] = min(cur["min_ratio"], p["held"] / p["supply"])
        elif cur:
            cur["to"] = p["t"]
            episodes.append(cur)
            cur = None
    if cur:
        episodes.append(cur)
    return {
        "updated_at": now, "token": TOKEN, "bridge": BRIDGE, "vault_address": vault,
        "reserve": reserve, "deposit_quorum": quorum, "min_withdraw": min_withdraw, "multisig": multisig,
        "signers": signer_rows,
        "deposits": {"count": len(minted), "total": sum(e["amount"] for e in minted.values()), "unminted": unminted},
        "withdrawals": {"count": len(ev["WithdrawRequested"]), "total": sum(e["amount"] for e in ev["WithdrawRequested"]),
                        "paid": len(paid), "pending": pending,
                        "median_hours": round(statistics.median(hours), 2) if hours else None,
                        "recent": sorted(paid, key=lambda p: -p["requested_at"])[:20]},
        "fees": {"vault_paid_miner_fees": vault_fees, "requested_minus_received": user_diff,
                 "external_fee_inputs": {a: v for a, v in sorted(fee_wallets.items(), key=lambda x: -x[1])}},
        "non_bridge_flows": {"out": unrequested, "in": unminted},
        "timeline": timeline,
        "lowest_ratio": None if not low else {"t": low["t"], "ratio": low["held"] / low["supply"]},
        "under_backed_episodes": episodes,
        "signer_set_changes": len(ev["SignerRemoved"]) + len(ev["DepositQuorumSet"]),
        "alerts": alerts,
    }


def badge(ratio):
    label, value = "strkBTC reserve", "n/a" if ratio is None else f"{ratio * 100:.4f}%"
    color = "#9f9f9f" if ratio is None else ("#2e7d32" if ratio >= MIN_RESERVE_RATIO else "#c62828")
    lw, vw = 104, 8 * len(value) + 12
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{lw + vw}" height="20" role="img" aria-label="{label}: {value}">'
            f'<rect width="{lw}" height="20" fill="#555"/><rect x="{lw}" width="{vw}" height="20" fill="{color}"/>'
            f'<g fill="#fff" font-family="Verdana,DejaVu Sans,sans-serif" font-size="11">'
            f'<text x="7" y="14">{label}</text><text x="{lw + 6}" y="14">{value}</text></g></svg>')


def write(name, obj):
    os.makedirs(DATA, exist_ok=True)
    tmp = os.path.join(DATA, name + ".tmp")
    with open(tmp, "w") as f:
        if isinstance(obj, str):
            f.write(obj)
        else:
            json.dump(obj, f, indent=1 if name != "state.json" else None, separators=None if name != "state.json" else (",", ":"))
    os.replace(tmp, os.path.join(DATA, name))


def main():
    state = load_state()
    log("[1] supply and bridge parameters")
    sup = call(TOKEN, SEL["total_supply"])
    supply = u256(sup[0], sup[1])
    quorum = int(call(BRIDGE, SEL["get_quorum"])[0], 16)
    mw = call(BRIDGE, SEL["get_min_withdraw_amount"])
    head = scan_events(state)
    held = scan_btc(state)
    now = int(time.time())
    latest = analyze(state, supply, held, quorum, u256(mw[0], mw[1]), now)
    latest["starknet_block"] = head

    hp = os.path.join(DATA, "history.json")
    history = json.load(open(hp)) if os.path.exists(hp) else []
    history.append({"t": now, "supply": supply, "held": held})
    history = history[-24 * 365:]

    write("state.json", state)
    write("latest.json", latest)
    write("history.json", history)
    write("badge.svg", badge(latest["reserve"]["ratio"]))
    r = latest["reserve"]
    print(f"supply {supply / 1e8:.8f}  held {held / 1e8:.8f}  ratio {r['ratio'] * 100:.5f}%  "
          f"alerts {len(latest['alerts'])}  rpc {_rpc}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("error:", e, file=sys.stderr)
        sys.exit(1)
