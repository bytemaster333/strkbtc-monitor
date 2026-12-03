#!/usr/bin/env python3
"""Day-0 feasibility check for an independent strkBTC backing monitor.

Answers, from public data only:
  1. strkBTC total supply on Starknet
  2. bridge contract address and deposit quorum
  3. deposit / withdraw / signer events emitted by the bridge
  4. which Bitcoin address(es) the deposits went to, their script type,
     current balance, and (if ever spent) the k-of-n of the multisig

Python 3 stdlib only. Read-only. Usage:
  python3 scripts/day0.py            # writes day0.json next to this script
  STARKNET_RPC=https://... python3 scripts/day0.py
"""
import json, os, sys, time, urllib.request, urllib.error

TOKEN = "0x0787150e306e6eae6e3f79dea881770e8bbff2c1b8eb490f969669ee945b3135"
DECIMALS = 8

# starknet_keccak selectors (computed from the names in starkware-libs/strkBTC)
SEL = {
    "total_supply": "0x1557182e4359a1f0c6301278e8f5b35a776ab58d39892581e357578fb287836",
    "permitted_minter": "0x1390569bb0a3a722eb4228e8700301347da081211d5c2ded2db22ef389551ab",
    "get_permitted_minter": "0x3e22506ae099e2203564cd5718135c72906afacd680c206cc5a64612dbf3d40",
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
TRANSFER = "0x99cd8bde557814842a3121e8ddfd433a539b8c9f14bf31ebf108d12e6196e9"

RPCS = [u for u in [os.environ.get("STARKNET_RPC")] if u] + [
    "https://starknet-rpc.publicnode.com",
    "https://starknet.drpc.org",
    "https://rpc.starknet.lava.build",
    "https://api.zan.top/public/starknet-mainnet",
    "https://api.cartridge.gg/x/starknet/mainnet",
    "https://api.cartridge.gg/x/starknet/mainnet/rpc/v0_8",
    "https://starknet-mainnet.public.blastapi.io/rpc/v0_8",
    "https://free-rpc.nethermind.io/mainnet-juno",
]
BTC_APIS = [u for u in [os.environ.get("BTC_API")] if u] + ["https://mempool.space/api", "https://blockstream.info/api"]


def btc(path):
    errors = []
    for base in BTC_APIS:
        try:
            return http(base + path, timeout=15)
        except Exception as e:
            errors.append(f"{base}: {e}")
    raise RuntimeError("; ".join(errors))


def http(url, body=None, timeout=90):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"content-type": "application/json", "user-agent": "strkbtc-day0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


RPC = None


def rpc(method, params):
    """Try the endpoint that worked last, then the others; fail over on errors and timeouts."""
    global RPC
    order = ([RPC] if RPC else []) + [u for u in RPCS if u != RPC]
    errors = []
    for url in order:
        try:
            r = http(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            if "error" in r:
                raise RuntimeError(r["error"])
            RPC = url
            return r["result"]
        except (urllib.error.URLError, RuntimeError, TimeoutError, OSError, ValueError) as e:
            errors.append(f"  {url}: {e}")
    raise RuntimeError(f"{method} failed on every RPC:\n" + "\n".join(errors))


FROM_BLOCK = None


def block_at(ts):
    """Binary search the first block with timestamp >= ts."""
    lo, hi = 0, rpc("starknet_blockNumber", [])
    while lo < hi:
        mid = (lo + hi) // 2
        t = rpc("starknet_getBlockWithTxHashes", {"block_id": {"block_number": mid}})["timestamp"]
        if t < ts:
            lo = mid + 1
        else:
            hi = mid
    return lo


def call(addr, sel):
    return rpc("starknet_call", {"request": {"contract_address": addr, "entry_point_selector": sel, "calldata": []}, "block_id": "latest"})


def u256(lo, hi):
    return int(lo, 16) + (int(hi, 16) << 128)


def bytearray_at(felts, i):
    """Decode a Cairo ByteArray starting at felts[i]; returns (str, next_index)."""
    n = int(felts[i], 16)
    out = b""
    for k in range(n):
        out += int(felts[i + 1 + k], 16).to_bytes(31, "big")
    pend = int(felts[i + 1 + n], 16)
    plen = int(felts[i + 2 + n], 16)
    if plen:
        out += pend.to_bytes(plen, "big")
    return out.decode("ascii", "replace"), i + 3 + n


def events(address, key, limit=5000):
    out, token = [], None
    while True:
        f = {"from_block": {"block_number": FROM_BLOCK or 0}, "to_block": "latest", "address": address, "keys": [[key]], "chunk_size": 500}
        if token:
            f["continuation_token"] = token
        r = rpc("starknet_getEvents", {"filter": f})
        out += r["events"]
        token = r.get("continuation_token")
        print(f"      ...{len(out)} events", end="\r", flush=True)
        if not token or len(out) >= limit:
            return out


def find_bridge():
    for name in ("permitted_minter", "get_permitted_minter"):
        try:
            return call(TOKEN, SEL[name])[0], name
        except Exception:
            pass
    # fallback: the contract that emits DepositMinted in a mint transaction
    for ev in events(TOKEN, TRANSFER, limit=200):
        frm = ev["keys"][1] if len(ev["keys"]) > 1 else ev["data"][0]
        if int(frm, 16) != 0:
            continue
        rc = rpc("starknet_getTransactionReceipt", {"transaction_hash": ev["transaction_hash"]})
        for e in rc["events"]:
            if e["keys"] and e["keys"][0] == EV["DepositMinted"]:
                return e["from_address"], "mint receipt"
    return None, "not found"


def main():
    res = {"token": TOKEN, "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    sup = call(TOKEN, SEL["total_supply"])
    res["total_supply_btc"] = u256(sup[0], sup[1]) / 10**DECIMALS
    print(f"[1] strkBTC total supply: {res['total_supply_btc']:.8f} BTC   (rpc: {RPC})")
    global FROM_BLOCK
    # strkBTC contracts were deployed before the May 12, 2026 launch; start scanning at Apr 1, 2026
    FROM_BLOCK = block_at(1775001600)
    res["from_block"] = FROM_BLOCK
    print(f"    scanning events from block {FROM_BLOCK} (2026-04-01)")

    bridge, how = find_bridge()
    res["bridge"] = bridge
    print(f"[2] bridge: {bridge} (via {how})")
    if not bridge:
        print("    could not locate bridge; stop here and send me this output")
        return finish(res)
    for name in ("get_quorum", "get_min_withdraw_amount"):
        try:
            v = call(bridge, SEL[name])
            res[name] = int(v[0], 16) if name == "get_quorum" else u256(v[0], v[1]) / 10**DECIMALS
            print(f"    {name}: {res[name]}")
        except Exception as e:
            print(f"    {name}: error {e}")

    counts, minted, deposits, signers = {}, 0, [], []
    for name, key in EV.items():
        print(f"    reading {name} events...")
        try:
            evs = events(bridge, key)
        except Exception as e:
            print(f"    {name}: {e}")
            counts[name] = "error"
            continue
        counts[name] = len(evs)
        for e in evs:
            k, d = e["keys"], e["data"]
            if name == "DepositMinted":
                txid, _ = bytearray_at(k, 1)
                vout, amt = int(d[0], 16), u256(d[1], d[2])
                minted += amt
                deposits.append({"txid": txid, "vout": vout, "amount": amt / 10**DECIMALS, "block": e.get("block_number")})
            elif name == "SignerRegistered":
                pk, _ = bytearray_at(k, 2)
                signers.append({"signer": k[1], "btc_public_key": pk, "block": e.get("block_number")})
    res["event_counts"], res["minted_btc"] = counts, minted / 10**DECIMALS
    res["signers_registered"] = signers
    print(f"[3] bridge events: {counts}")
    print(f"    minted via deposits: {res['minted_btc']:.8f} BTC across {len(deposits)} deposits; signers registered: {len(signers)}")

    res["deposits"] = deposits
    finish(res)  # checkpoint: the Bitcoin part can be rerun alone with --btc-only
    btc_part(res)


def btc_part(res):
    deposits = res["deposits"]
    print(f"[4] Bitcoin side: looking up {min(len(deposits), 12)} deposit transactions")
    addrs = {}
    for n, dep in enumerate(deposits[:12], 1):
        print(f"    {n:2d} {dep['txid'][:16]}... ", end="", flush=True)
        try:
            tx = btc(f"/tx/{dep['txid']}")
        except Exception:
            try:  # txid may be stored in the other byte order
                tx = btc(f"/tx/{bytes.fromhex(dep['txid'])[::-1].hex()}")
            except Exception as e:
                dep["btc_error"] = str(e)
                print("error:", e)
                continue
        o = tx["vout"][dep["vout"]]
        dep["btc_address"], dep["script_type"] = o.get("scriptpubkey_address"), o.get("scriptpubkey_type")
        addrs.setdefault(o.get("scriptpubkey_address"), o.get("scriptpubkey_type"))
        print(o.get("scriptpubkey_type"), o.get("scriptpubkey_address"))
    held, addr_info = 0, []
    for a, typ in addrs.items():
        info = {"address": a, "type": typ}
        try:
            st = btc(f"/address/{a}")["chain_stats"]
            bal = st["funded_txo_sum"] - st["spent_txo_sum"]
            held += bal
            info["balance_btc"] = bal / 1e8
            last = None
            for page in range(40):  # walk history back until a spend reveals the witness script
                txs = btc(f"/address/{a}/txs" + (f"/chain/{last}" if last else ""))
                if not txs:
                    break
                for t in txs:
                    for vin in t["vin"]:
                        if (vin.get("prevout") or {}).get("scriptpubkey_address") == a:
                            info["spend_example"] = t["txid"]
                            info["witness_script"] = vin.get("inner_witnessscript_asm")
                            break
                    if "spend_example" in info:
                        break
                if "spend_example" in info:
                    break
                last = txs[-1]["txid"]
                print(f"    searching older transactions for a spend (page {page + 1})", end="\r", flush=True)
                time.sleep(0.3)
        except Exception as e:
            info["error"] = str(e)
        addr_info.append(info)
        time.sleep(0.3)
    res["btc_addresses"], res["btc_held"] = addr_info, held / 1e8
    print(f"    distinct deposit addresses: {len(addr_info)}")
    for i in addr_info:
        print(f"    {i['address']}  type={i['type']}  balance={i.get('balance_btc')}  multisig={i.get('witness_script') or 'not revealed yet'}")
    print(f"    BTC held at deposit addresses: {res['btc_held']:.8f}  vs supply {res['total_supply_btc']:.8f}")
    # k-of-n and key comparison with the signers registered on Starknet
    reg = [x["btc_public_key"].lower().removeprefix("0x") for x in res.get("signers_registered", [])]
    for i in addr_info:
        ws = (i.get("witness_script") or "").split()
        if "OP_CHECKMULTISIG" not in ws:
            continue
        k = ws[0].replace("OP_PUSHNUM_", "")
        keys = [w.lower() for w in ws if len(w) in (66, 130)]
        n = ws[-2].replace("OP_PUSHNUM_", "")
        i["k_of_n"] = f"{k}-of-{n}"
        i["keys_match_starknet_signers"] = sorted(keys) == sorted(reg)
        print(f"    multisig rule: {k}-of-{n}; spend example {i['spend_example']}")
        print(f"    bitcoin multisig keys == Starknet registered signer keys: {i['keys_match_starknet_signers']}")
        if not i["keys_match_starknet_signers"]:
            print("      multisig keys:", keys)
            print("      starknet keys:", reg)
    return finish(res)


def finish(res):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "day0.json")
    with open(path, "w") as f:
        json.dump(res, f, indent=2)
    print(f"\nwrote {path}")


if __name__ == "__main__":
    try:
        if "--btc-only" in sys.argv:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "day0.json")) as f:
                btc_part(json.load(f))
        else:
            main()
    except Exception as e:
        print("error:", e)
        sys.exit(1)
