"""Offline tests for the pure parts of the collector: python3 -m unittest collector/test_collect.py"""
import os, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collect as c

VAULT = "bc1qvault"
K = ["02" + "a" * 64, "02" + "b" * 64, "03" + "c" * 64, "03" + "d" * 64, "02" + "e" * 64]
WS = "OP_PUSHNUM_3 " + " ".join("OP_PUSHBYTES_33 " + k for k in K) + " OP_PUSHNUM_5 OP_CHECKMULTISIG"


def ba(s):
    b = s.encode()
    full = [b[i:i + 31] for i in range(0, len(b) - len(b) % 31, 31)]
    rest = b[len(full) * 31:]
    return [hex(len(full))] + [hex(int.from_bytes(w, "big")) for w in full] + [hex(int.from_bytes(rest, "big") if rest else 0), hex(len(rest))]


def state():
    signers = [{"signer": f"0x{i}", "btc_public_key": K[i], "block": 1, "tx": "t"} for i in range(5)]
    dep = lambda txid, amt, blk: {"btc_txid": txid, "vout": 0, "amount": amt, "destination": "0xuser", "block": blk, "tx": "t"}
    wit = lambda txid, s, blk: dict(dep(txid, 0, blk), signer=s)
    ev = {k: [] for k in c.EV}
    ev["SignerRegistered"] = signers
    ev["DepositMinted"] = [dep("d1", 100_000_000, 20), dep("d2", 50_000_000, 30)]
    ev["DepositWitnessed"] = [wit("d1", f"0x{i}", 10 + i) for i in range(5)] + [wit("d2", f"0x{i}", 25 + i) for i in range(5)]
    ev["WithdrawRequested"] = [
        {"caller": "0xu", "btc_destination": "bc1quser", "amount": 30_000_000, "block": 40, "tx": "t"},
        {"caller": "0xu", "btc_destination": "bc1qother", "amount": 10_000_000, "block": 50, "tx": "t"},
    ]
    ts = {str(b): 1_000_000 + b * 60 for b in range(0, 60)}
    txs = {
        "d1": {"txid": "d1", "confirmed": True, "block_time": 1_000_000, "fee": 300, "from_vault": 0, "ins": [{"addr": "x", "value": 1}],
               "outs": [{"addr": VAULT, "value": 100_000_000, "n": 0}]},
        "d2": {"txid": "d2", "confirmed": True, "block_time": 1_000_000 + 20 * 60, "fee": 300, "from_vault": 0, "ins": [{"addr": "x", "value": 1}],
               "outs": [{"addr": VAULT, "value": 50_000_000, "n": 0}]},
        "d3": {"txid": "d3", "confirmed": True, "block_time": 1_000_000, "fee": 300, "from_vault": 0, "ins": [{"addr": "x", "value": 1}],
               "outs": [{"addr": VAULT, "value": 7_000, "n": 0}]},
        "w1": {"txid": "w1", "confirmed": True, "block_time": 1_000_000 + 45 * 60, "fee": 700, "from_vault": 100_000_000,
               "ins": [{"addr": VAULT, "value": 100_000_000, "witness_script": WS}],
               "outs": [{"addr": "bc1quser", "value": 30_000_000, "n": 0}, {"addr": VAULT, "value": 69_999_300, "n": 1}]},
    }
    return {"last_block": 59, "events": ev, "block_ts": ts, "btc_txs": txs, "vault": VAULT}


class T(unittest.TestCase):
    def test_bytearray_roundtrip(self):
        for s in ["", "ab", "bc1q3e8fswxnsp9vcfh4dprf9ufw7xwhwn22a6ny4qtdrdz58uwew49sxshfxc", "x" * 62]:
            self.assertEqual(c.bytearray_at(["0xsel"] + ba(s), 1)[0], s)

    def test_decode_withdraw(self):
        e = {"keys": ["0xsel", "0xcaller"] + ba("bc1qdest"), "data": ["0x5f5e100", "0x0"], "block_number": 7, "transaction_hash": "0xt"}
        d = c.decode("WithdrawRequested", e)
        self.assertEqual((d["btc_destination"], d["amount"], d["caller"]), ("bc1qdest", 100_000_000, "0xcaller"))

    def test_multisig(self):
        m = c.parse_multisig(WS)
        self.assertEqual((m["k"], m["n"], len(m["keys"])), (3, 5, 5))

    def test_analyze(self):
        s = state()
        held = 69_999_300 + 50_000_000 + 7_000
        out = c.analyze(s, supply=120_000_000, held=held, quorum=3, min_withdraw=10_000_000, now=1_000_000 + 30 * 3600)
        self.assertTrue(out["multisig"]["keys_match_registered_signers"])
        self.assertEqual(out["multisig"]["k"], 3)
        self.assertEqual(out["withdrawals"]["paid"], 1)
        self.assertEqual(len(out["withdrawals"]["pending"]), 1)  # bc1qother never paid
        self.assertEqual(out["fees"]["vault_paid_miner_fees"], 700)
        self.assertEqual([u["btc_txid"] for u in out["deposits"]["unminted"]], ["d3"])
        # signer 0 witnessed d1 at block 10 = 10 min after confirmation, d2 at block 25 = 5 min after
        s0 = next(r for r in out["signers"] if r["starknet_address"] == "0x0")
        self.assertEqual((s0["witnessed"], s0["median_minutes"], s0["p90_minutes"]), (2, 7.5, 10.0))
        kinds = " ".join(a["text"] for a in out["alerts"])
        self.assertIn("pending", kinds)
        self.assertIn("not minted", kinds)
        self.assertEqual(out["non_bridge_flows"]["out"], [])
        self.assertEqual(out["timeline"][-1]["held"], held)

    def test_unrequested_outflow_and_episode(self):
        s = state()
        s["btc_txs"]["x1"] = {"txid": "x1", "confirmed": True, "block_time": 1_000_000 + 55 * 60, "fee": 1000, "from_vault": 69_999_300,
                              "ins": [{"addr": VAULT, "value": 69_999_300}, {"addr": "bc1qfee", "value": 1000}],
                              "outs": [{"addr": "bc1qelsewhere", "value": 60_000_000, "n": 0}, {"addr": VAULT, "value": 9_999_300, "n": 1}]}
        out = c.analyze(s, 120_000_000, 50_000_000 + 7_000 + 9_999_300, 3, 0, 1_000_000 + 2 * 3600)
        self.assertEqual([u["destination"] for u in out["non_bridge_flows"]["out"]], ["bc1qelsewhere"])
        self.assertTrue(any("without a withdrawal request" in a["text"] for a in out["alerts"]))
        self.assertEqual(len(out["under_backed_episodes"]), 1)
        self.assertLess(out["lowest_ratio"]["ratio"], 0.6)
        self.assertEqual(out["fees"]["external_fee_inputs"], {"bc1qfee": 1000})

    def test_key_mismatch_alert(self):
        s = state()
        s["events"]["SignerRegistered"][0]["btc_public_key"] = "02" + "f" * 64
        out = c.analyze(s, 120_000_000, 120_000_000, 3, 0, 1_000_000)
        self.assertFalse(out["multisig"]["keys_match_registered_signers"])
        self.assertTrue(any("differ" in a["text"] for a in out["alerts"]))

    def test_badge(self):
        self.assertIn("99.9998%", c.badge(0.999998))
        self.assertIn("n/a", c.badge(None))


if __name__ == "__main__":
    unittest.main()
