"""Exact 0/1 knapsack solver (Python 3.13, standard library only).

Reads one batch from /input/<id>.in (or argv[1]) and writes one answer
per case to /output/<id>.out (or argv[2]).

Method per case (all exact):
  * drop items heavier than W and items of value 0 (they can never help);
  * if every usable item fits, the answer is the sum of values;
  * capacity DP packed into one big int (SWAR: lanes sized to the
    largest value, one guard bit per lane) when the capacity is the
    cheaper dimension;
  * value DP packed the same way (lanes hold the minimum weight that
    reaches each value) when the total value is the cheaper dimension;
  * meet-in-the-middle with a Pareto frontier when n <= 30 and both
    DP dimensions are huge;
  * a Pareto-frontier DP as a safety net for anything else.
"""

import os
import sys
from bisect import bisect_right

def _lane_bits(max_lane_value):
    """Smallest multiple of 8 (8..64) whose top bit can be a guard bit.

    Lane values must stay below 2**(L-1); L a multiple of 8 keeps the
    value-DP lane extraction byte-aligned.
    """
    need = max_lane_value.bit_length() + 1
    lanes = ((need + 7) // 8) * 8
    return max(8, min(64, lanes))


def _pack_masks(nlanes, lane):
    """Return (repunit, guard_mask, all_mask) for nlanes lanes of `lane` bits."""
    repunit = ((1 << (lane * nlanes)) - 1) // ((1 << lane) - 1)
    guard = repunit << (lane - 1)
    allmask = (1 << (lane * nlanes)) - 1
    return repunit, guard, allmask


def _lane_max(a, b, guard, allmask, lane):
    """Per-lane max of two packed ints (guard bit of every lane is 0)."""
    m = ((a | guard) - (b & ~guard)) & guard
    sel = (m >> (lane - 1)) * ((1 << lane) - 1)
    return ((a & sel) | (b & ~sel)) & allmask


def _lane_min(a, b, guard, allmask, lane):
    """Per-lane min of two packed ints (guard bit of every lane is 0)."""
    m = ((b | guard) - (a & ~guard)) & guard
    sel = (m >> (lane - 1)) * ((1 << lane) - 1)
    return ((a & sel) | (b & ~sel)) & allmask


def _swar_capacity(items, W, sumV):
    """DP over capacities: lane w holds the best value with weight <= w."""
    lane = _lane_bits(sumV)
    nlanes = W + 1
    repunit, guard, allmask = _pack_masks(nlanes, lane)
    dp = 0
    for w, v in items:
        sh = (dp << (lane * w)) & allmask
        # Add v only to lanes >= w: lighter capacities cannot take the item.
        sh = (sh + ((v * repunit) << (lane * w))) & allmask
        dp = _lane_max(dp, sh, guard, allmask, lane)
    return (dp >> (lane * W)) & ((1 << lane) - 1)


def _swar_value(items, sumV, sumW, W):
    """DP over values: lane v holds the min weight reaching value v.

    Unreachable lanes start at sumW (a weight no real solution can
    exceed is impossible once every usable item fits is ruled out, so
    sumW > W and any lane still >= sumW is unreachable).
    """
    lane = _lane_bits(2 * sumW)
    nlanes = sumV + 1
    repunit, guard, allmask = _pack_masks(nlanes, lane)
    lane_mask = (1 << lane) - 1
    dp = (sumW * repunit) & ~lane_mask  # lane 0 = 0, the rest = sumW
    for w, v in items:
        # Lanes < v stay unreachable (sumW); add w only to lanes >= v.
        low = (1 << (lane * v)) - 1
        sh = ((dp << (lane * v)) & allmask) | (sumW * repunit & low)
        sh = (sh + ((w * repunit) << (lane * v))) & allmask
        dp = _lane_min(dp, sh, guard, allmask, lane)
    # Largest value whose min weight fits.
    lane_bytes = lane // 8
    raw = dp.to_bytes((lane * nlanes + 7) // 8, "little")
    for val in range(sumV, -1, -1):
        if int.from_bytes(raw[lane_bytes * val:lane_bytes * val + lane_bytes],
                          "little") <= W:
            return val
    return 0


def _mitm(items, W):
    """Meet in the middle with Pareto-pruned subset frontiers.

    Subsets are packed into one int per subset, (weight << 48) | value
    (subset values stay below 2**48), so sorting compares ints.
    """
    shift = 48
    vmask = (1 << shift) - 1
    half = len(items) // 2
    left, right = items[:half], items[half:]

    def frontier(part):
        keys = [0]
        for w, v in part:
            add = (w << shift) | v
            lim = W - w
            keys += [k + add for k in keys if (k >> shift) <= lim]
        keys.sort()
        out_w = []
        out_v = []
        best = -1
        for k in keys:
            v = k & vmask
            if v > best:
                out_w.append(k >> shift)
                out_v.append(v)
                best = v
        return out_w, out_v

    lw, lv = frontier(left)
    rw, rv = frontier(right)
    ans = 0
    for w, v in zip(lw, lv):
        i = bisect_right(rw, W - w) - 1
        if i >= 0 and v + rv[i] > ans:
            ans = v + rv[i]
    return ans


def _pareto(items, W):
    """Pareto-frontier DP (safety net; exact, slower than SWAR)."""
    ws = [0]
    vs = [0]
    for w, v in items:
        merged_w = []
        merged_v = []
        i = j = 0
        n = len(ws)
        best = -1
        # Merge (ws, vs) with (ws+w, vs+v), both sorted by weight.
        while i < n or j < n:
            if j >= n or (i < n and ws[i] <= ws[j] + w):
                cw, cv = ws[i], vs[i]
                i += 1
            else:
                cw, cv = ws[j] + w, vs[j] + v
                j += 1
            if cw > W:
                continue
            if cv > best:
                merged_w.append(cw)
                merged_v.append(cv)
                best = cv
        ws, vs = merged_w, merged_v
    return vs[-1] if vs else 0


def solve_case(items, W):
    """items: list of (weight, value). Returns the exact optimum."""
    usable = [(w, v) for w, v in items if w <= W and v > 0]
    if not usable:
        return 0
    sumW = 0
    sumV = 0
    for w, v in usable:
        sumW += w
        sumV += v
    if sumW <= W:
        return sumV
    # Exact reduction: among items of the same weight only the
    # floor(W / w) most valuable can ever be taken together.
    by_weight = {}
    for w, v in usable:
        by_weight.setdefault(w, []).append(v)
    kept = []
    for w, vals in by_weight.items():
        k = W // w
        if len(vals) > k:
            vals.sort(reverse=True)
            vals = vals[:k]
        kept.extend((w, v) for v in vals)
    usable = kept
    n = len(usable)
    sumV = sum(v for _, v in usable)
    sumW = sum(w for w, _ in usable)
    cap_lanes = W + 1
    val_lanes = sumV + 1
    if n <= 30 and cap_lanes > 4096 and val_lanes > 4096:
        return _mitm(usable, W)
    if cap_lanes <= val_lanes and cap_lanes <= 200000:
        return _swar_capacity(usable, W, sumV)
    if val_lanes <= 200000:
        return _swar_value(usable, sumV, sumW, W)
    if n <= 34:
        return _mitm(usable, W)
    return _pareto(usable, W)


def solve_all(data):
    """data: flat list of ints. Returns the list of answers."""
    it = iter(data)
    t = next(it)
    out = []
    for _ in range(t):
        n = next(it)
        W = next(it)
        items = [(next(it), next(it)) for _ in range(n)]
        out.append(solve_case(items, W))
    return out


def main(argv):
    if len(argv) > 1:
        in_path = argv[1]
        out_path = argv[2] if len(argv) > 2 else None
    else:
        names = sorted(os.listdir("/input"))
        in_name = next(n for n in names if n.endswith(".in"))
        in_path = os.path.join("/input", in_name)
        out_path = None
    with open(in_path, "rb") as f:
        data = list(map(int, f.read().split()))
    answers = solve_all(data)
    text = "\n".join(map(str, answers)) + "\n"
    if out_path is None:
        base = os.path.basename(in_path)
        stem = base[:-3] if base.endswith(".in") else base
        out_path = os.path.join("/output", stem + ".out")
        os.makedirs("/output", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(text)


if __name__ == "__main__":
    main(sys.argv)
