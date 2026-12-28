"""Local-only video replay. Pixel features are cues, not gameplay or input facts."""
import argparse
import csv
import json
import math
import os
from pathlib import Path
import tempfile

import cv2
import numpy as np

FIELDS = (
    "frame", "t_s", "clock_light", "objective_light", "lock_hint_light",
    "player_hud_gold", "scene_gold", "scene_red", "q_white_core_d0",
    "q_orange_sectors_d0", "q_white_core_d60", "q_orange_sectors_d60",
    "e_white_core_d0", "e_white_core_d60", "q_input", "q_release",
)
CLIENT_SIZE = (1920, 1080)
# The portable build has image processing but omits OpenCV's video I/O module.
# The public property IDs also let a supplied capture work in this environment.
POS_MSEC = getattr(cv2, "CAP_PROP_POS_MSEC", 0)
FPS = getattr(cv2, "CAP_PROP_FPS", 5)
FRAME_COUNT = getattr(cv2, "CAP_PROP_FRAME_COUNT", 7)
_DY, _DX = np.ogrid[-45:46, -45:46]
_RING = ((_DX**2 + _DY**2) > 35**2) & ((_DX**2 + _DY**2) < 44**2)


def client_crop(frame, box):
    """Use only an explicit, independently inspected 1920x1080 client box."""
    if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3:
        raise ValueError("invalid BGR frame")
    x, y, w, h = box
    if (w, h) != CLIENT_SIZE or min(x, y) < 0 or x + w > frame.shape[1] or y + h > frame.shape[0]:
        raise ValueError("client crop must be an in-bounds 1920x1080 box")
    return frame[y:y+h, x:x+w]


def _light(frame, box):
    x, y, r, b = box
    return int(np.count_nonzero(frame[y:b, x:r, :].min(axis=2) > 180))


def _q(frame, x):
    patch = frame[930:1021, x-45:x+46, :]
    b, g, r = patch.astype(np.int16).transpose(2, 0, 1)
    orange = _RING & (r > 207) & (r-g > 44) & (g-b > 16)
    return (_light(frame, (x-27, 948, x+27, 1002)),
            sum(np.count_nonzero(orange[i:j, k:m]) >= 12
                for i, j in ((0, 45), (46, 91)) for k, m in ((0, 45), (46, 91))))


def observe(frame):
    """Cheap photometry only, including two known candidate skill layouts."""
    if frame.shape != (1080, 1920, 3):
        raise ValueError("use the verified client crop before running probes")
    # Ignore edge UI, including account-related corner details. No OCR or ID extraction.
    scene = cv2.resize(frame[250:830, 350:1580], (246, 116), interpolation=cv2.INTER_AREA)
    h, s, v = cv2.cvtColor(scene, cv2.COLOR_BGR2HSV).transpose(2, 0, 1)
    gold = (13 <= h) & (h <= 43) & (s > 85) & (v > 200)
    red = ((h < 12) | (h > 171)) & (s > 130) & (v > 170)
    b, g, r = frame[968:1050, 785:1175, :].astype(np.int16).transpose(2, 0, 1)
    q0, ring0 = _q(frame, 1694)
    q60, ring60 = _q(frame, 1754)
    return dict(clock_light=_light(frame, (870, 140, 999, 214)),
                objective_light=_light(frame, (54, 235, 390, 309)),
                lock_hint_light=_light(frame, (1770, 528, 1905, 574)),
                player_hud_gold=int(np.count_nonzero((r > 175) & (r > g) & (g-b > 30))),
                scene_gold=int(np.count_nonzero(gold)), scene_red=int(np.count_nonzero(red)),
                q_white_core_d0=q0, q_orange_sectors_d0=ring0,
                q_white_core_d60=q60, q_orange_sectors_d60=ring60,
                e_white_core_d0=_light(frame, (1781, 845, 1835, 899)),
                e_white_core_d60=_light(frame, (1841, 845, 1895, 899)),
                q_input="unknown", q_release="unconfirmed")


def _decoded(capture, box):
    """Yield (index, timestamp, client) and reject unreadable or inconsistent video."""
    if not capture.isOpened():
        raise ValueError("unreadable video or invalid sample spacing")
    fps = float(capture.get(FPS))
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError("unreadable video, invalid FPS, or invalid sample spacing")
    expected = float(capture.get(FRAME_COUNT))
    # read() returns False both for EOF and for a decoder failure.
    if not math.isfinite(expected) or not expected.is_integer() or expected <= 0:
        raise ValueError("decoder did not report a valid frame count")
    previous = -1.0
    index = 0
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        client = client_crop(frame, box)
        timestamp = round(float(capture.get(POS_MSEC)) / 1000, 6)
        if not math.isfinite(timestamp) or timestamp < 0 or timestamp <= previous:
            raise ValueError(f"decoder did not provide increasing timestamps at frame {index}")
        previous = timestamp
        yield index, timestamp, client
        index += 1
    if index != expected:
        raise ValueError(f"incomplete or inconsistent video: decoded {index} of {int(expected)} frames")


def replay(capture, box, every):
    if not isinstance(every, int) or every < 1:
        raise ValueError("unreadable video or invalid sample spacing")
    for index, timestamp, client in _decoded(capture, box):
        if index % every == 0:
            yield dict(frame=index, t_s=f"{timestamp:.6f}", **observe(client))


# 中央化解/闪避提示回放：只调用真实 Player.step 与 Decision，记录识别和拟派发动作，不发送输入。
PROMPT_FIELDS = ("frame", "t_s", "raw_parry", "raw_dodge", "page", "parry", "dodge", "action", "error",
                 "bridged", "reject")


def load_features(root):
    """与 OK 运行时相同的 FeatureSet 与模板目录；需安装 ok-script。"""
    from ok.feature.FeatureSet import FeatureSet
    root = Path(root).resolve()
    return FeatureSet(False, str(root / "assets" / "features.json"), 0, 0,
                      template_folder=str(root / "assets" / "templates"))


def prompt_replay(capture, box, every, features, config):
    if not isinstance(every, int) or every < 1:
        raise ValueError("unreadable video or invalid sample spacing")
    return prompt_steps(((index, timestamp, client) for index, timestamp, client in _decoded(capture, box)
                         if index % every == 0), features, config)


def prompt_steps(frames, features, config):
    """frames：按时间递增的 (帧号, 秒, 1920×1080 客户区)。录像与帧序列回放（tools/offline_replay.py）共用。"""
    from types import SimpleNamespace
    from src.daily_flow.modules import combat
    task = SimpleNamespace(config=config)
    player = decision = None
    for index, timestamp, client in frames:
        if player is None:
            if not features.check_size(client):
                raise ValueError("templates not loaded")
            player = combat.Player(combat.prompt_regions(features, config))
            decision = combat.Decision()
        hit = combat.frame_hit(client, features) if hasattr(combat, "frame_hit") else _legacy_hit(client, features)
        error = ""
        try:
            # 只看中央提示本身，不经页面确认，用来区分识别漏检与页面未确认。
            raw = {kind: int(bool(getattr(combat, "center_" + kind, lambda _: False)(hit)))
                   for kind in ("parry", "dodge")}
            # 旧版 step 没有时间参数，供对照时仍可运行。
            state = player.step(client, task, hit, *((timestamp,) if hasattr(combat, "BRIDGE_SECONDS") else ()))
        except RuntimeError as failure:
            # 实机中同样的异常会停止战斗任务。这里记录后按未知画面继续统计。
            error = str(failure)
            raw = dict(parry=0, dodge=0)
            state = dict(page="unknown", parry=False, dodge=False)
        if error:
            decision.interrupt()
            action = None
        else:
            action = decision.next_action(state, config, timestamp)
        yield dict(frame=index, t_s=f"{timestamp:.6f}", raw_parry=raw["parry"], raw_dodge=raw["dodge"],
                   page=state["page"], parry=int(bool(state.get("parry"))), dodge=int(bool(state.get("dodge"))),
                   action=action or "", bridged=int(bool(state.get("bridged"))),
                   reject="" if error or state["page"] != "unknown" else getattr(player, "reject", ""), error=error)


# 限时战斗页面各项证据的逐帧匹配分（#168）。只有数字，不含画面内容；测试用它重放页面判断。
EVIDENCE_BOXES = {
    "clock": ((870, 140, 999, 214), ("clock",)),
    "objective": ((54, 235, 275, 308), ("objective",)),
    "objective_light": ((54, 235, 275, 308), ("objective_light",)),
}
RIGHT_BOXES = {"shift": (1767, 614, 1856, 655), "shift_key": (1789, 608, 1860, 660),
               "guard_hint": (1780, 568, 1859, 616), "lock_hint": (1780, 528, 1859, 571)}
EVIDENCE_FIELDS = ("frame", "t_s", *EVIDENCE_BOXES, "line_x", "line_y", "active", "done", "e_key", "e_x", "e_y", *RIGHT_BOXES, "parry", "dodge")


def page_evidence(client, features):
    """各项取搜索区内最高匹配分；右侧说明按 E 键位移平移，与 Player 相同。parry/dodge 为中央提示是否认到。"""
    from src.daily_flow.modules import combat

    def best(names, box):
        x, y, right, bottom = box
        found = (-1.0, 0, 0)
        for name in names:
            if not features.feature_exists("sp_auto_combat_" + name):
                continue
            mat = features.feature_dict["sp_auto_combat_" + name].mat
            crop = client[max(0, y):bottom, x:min(1920, right)]
            if mat.shape[0] > crop.shape[0] or mat.shape[1] > crop.shape[1]:
                continue
            _, score, _, at = cv2.minMaxLoc(cv2.matchTemplate(crop, mat, cv2.TM_CCOEFF_NORMED))
            found = max(found, (score, round(x + at[0] + mat.shape[1]/2), round(y + at[1] + mat.shape[0]/2)))
        return found

    features.check_size(client)
    row = {name: f"{best(names, box)[0]:.5f}" for name, (box, names) in EVIDENCE_BOXES.items()}
    _, x, y = best(("objective_light",), EVIDENCE_BOXES["objective_light"][0])
    left, top = 218+x-144, 259+y-270  # 计数随目标行移动，与 Player 相同
    row.update(line_x=x, line_y=y)
    for name, marks in (("active", ("single_active", "single_active_alt")), ("done", ("single_done", "single_done_alt"))):
        row[name] = f"{best(marks, (left-2, top-2, left+49, top+26))[0]:.5f}"
    score, x, y = best(("e_key",), (1740, 870, 1855, 928))
    row.update(e_key=f"{score:.5f}", e_x=x, e_y=y)
    dx, dy = x-1768, y-897
    for name, (left, top, right, bottom) in RIGHT_BOXES.items():
        row[name] = f"{best((name,), (left+dx, top+dy, right+dx, bottom+dy))[0]:.5f}"
    hit = combat.frame_hit(client, features)
    row.update(parry=int(bool(combat.center_parry(hit))), dodge=int(bool(combat.center_dodge(hit))))
    return row


def evidence_replay(capture, box, every, features):
    for index, timestamp, client in _decoded(capture, box):
        if index % every == 0:
            yield dict(frame=index, t_s=f"{timestamp:.6f}", **page_evidence(client, features))


def _legacy_hit(client, features):
    """供对照旧版 combat.py（无 frame_hit）时使用，与旧 run_combat 内的 hit 相同。"""
    from src.daily_flow.template_match import Feature, unique_hit

    def hit(name, x, y, r, b, threshold=.90):
        return unique_hit(client, features, Feature("sp_auto_" + name, (x/1920, y/1080, r/1920, b/1080)), threshold)
    return hit


def read_labels(path):
    """标注 CSV：kind(parry/dodge),first,last（含首尾帧号，逐帧人工核对）。"""
    with open(path, encoding="utf-8", newline="") as stream:
        labels = [(row["kind"], int(row["first"]), int(row["last"]))
                  for row in csv.DictReader(line for line in stream if not line.startswith("#"))]
    for kind, first, last in labels:
        if kind not in ("parry", "dodge") or not 0 <= first <= last:
            raise ValueError(f"invalid label {kind},{first},{last}")
    return labels


def _spread(values):
    return [round(min(values), 3), round(sum(values) / len(values), 3), round(max(values), 3)] if values else None


def summarise(rows, labels, fps=30.0):
    """按提示类型分别统计：段数、识别（不经页面确认/经页面确认）、首次识别与派发延迟、拟派发、漏检、误判和重复触发。"""
    rows = [dict(r, frame=int(r["frame"])) for r in rows]
    result = {}
    for kind in ("parry", "dodge"):
        segments = [(a, b) for k, a, b in labels if k == kind]

        def inside(frame):
            return any(a <= frame <= b for a, b in segments)

        def flag(row, name):
            return str(row.get(name, "")) == "1"
        raw, gated, fired, counts, frames, seen = [], [], [], [], 0, 0
        for a, b in segments:
            part = [r for r in rows if a <= r["frame"] <= b]
            frames += len(part)
            seen += sum(flag(r, "raw_" + kind) for r in part)
            for out, test in ((raw, lambda r: flag(r, "raw_" + kind)), (gated, lambda r: flag(r, kind)),
                              (fired, lambda r: r["action"] == kind)):
                hits = [r["frame"] for r in part if test(r)]
                out.append((hits[0] - a) / fps if hits else None)
            # 派发只会发生在识别到提示的帧上，段外派发都计为误触发。
            counts.append(sum(r["action"] == kind for r in part))
        stray = [r["frame"] for r in rows if r["action"] == kind and not inside(r["frame"])]
        result[kind] = dict(
            segments=len(segments),
            raw_detected=sum(v is not None for v in raw),
            raw_first_s=_spread([v for v in raw if v is not None]),
            raw_frames=f"{seen}/{frames}",
            raw_false_frames=[r["frame"] for r in rows if flag(r, "raw_" + kind) and not inside(r["frame"])],
            page_detected=sum(v is not None for v in gated),
            page_first_s=_spread([v for v in gated if v is not None]),
            false_frames=[r["frame"] for r in rows if flag(r, kind) and not inside(r["frame"])],
            answered=sum(v is not None for v in fired),
            first_action_s=_spread([v for v in fired if v is not None]),
            intended=sum(counts) + len(stray),
            missed=[seg for seg, v in zip(segments, fired) if v is None],
            repeated=[seg for seg, n in zip(segments, counts) if n > 1],
            false_actions=stray,
            errors=sum(1 for r in rows if r.get("error")),
        )
    return result


def _export(output, rows, fields=FIELDS):
    """Publish a complete file without replacing a concurrent writer's output."""
    stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=output.parent,
                                         prefix=".replay-", suffix=".tmp", delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            writer = csv.DictWriter(stream, fields)
            writer.writeheader()
            writer.writerows(rows)
        if os.name == "nt":
            temporary.rename(output)  # Windows refuses an existing destination.
        else:
            os.link(temporary, output)  # POSIX rename would replace the destination.
    finally:
        temporary.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--client", nargs=4, type=int, metavar=("X", "Y", "W", "H"), required=True)
    parser.add_argument("--every", type=int, default=3, help="sample every N decoded frames")
    parser.add_argument("--output", type=Path, required=True, help="new feature-only CSV")
    parser.add_argument("--prompts", action="store_true",
                        help="replay center parry/dodge recognition and intended actions (needs ok-script)")
    parser.add_argument("--enable", nargs="+", choices=("parry", "dodge", "attack"),
                        default=["parry", "dodge", "attack"], help="options switched on for --prompts")
    parser.add_argument("--labels", type=Path, help="per-segment labels CSV; prints a summary (with --prompts)")
    parser.add_argument("--evidence", action="store_true",
                        help="export per-frame battle page match scores only (needs ok-script)")
    args = parser.parse_args(argv)
    if not args.video.is_file() or args.video.suffix.lower() not in {".mp4", ".mov", ".mkv", ".avi", ".webm"}:
        parser.error("provide a local video file")
    if args.evidence and args.prompts:
        parser.error("choose --prompts or --evidence")
    if args.labels and not args.prompts:
        parser.error("--labels requires --prompts")
    if os.path.lexists(args.output):
        raise FileExistsError(args.output)
    if not callable(getattr(cv2, "VideoCapture", None)):
        parser.error("当前 OpenCV 缺少视频解码功能。请在单独安装 opencv-python-headless 的离线环境运行。")
    labels = read_labels(args.labels) if args.labels else None
    capture = cv2.VideoCapture(str(args.video))
    try:
        if args.evidence:
            if args.every < 1:
                parser.error("invalid sample spacing")
            features = load_features(Path(__file__).resolve().parents[1])
            _export(args.output, evidence_replay(capture, args.client, args.every, features), EVIDENCE_FIELDS)
            return
        if not args.prompts:
            _export(args.output, replay(capture, args.client, args.every))
            return
        from src.daily_flow.modules import combat
        # 回放开启化解、闪避与普攻，观察提示与普攻的让位；Q/E 不参与。
        config = {combat.OPTIONAL["parry"]: "parry" in args.enable, combat.OPTIONAL["dodge"]: "dodge" in args.enable,
                  combat.ATTACK: "attack" in args.enable, "大招 Q": False, "技能 E": False}
        features = load_features(Path(__file__).resolve().parents[1])
        fps = float(capture.get(FPS))
        rows = []

        def collect():
            for row in prompt_replay(capture, args.client, args.every, features, config):
                rows.append(row)
                yield row
        _export(args.output, collect(), PROMPT_FIELDS)
    finally:
        capture.release()
    if labels is not None:
        print(json.dumps(summarise(rows, labels, fps=fps), ensure_ascii=False))


if __name__ == "__main__":
    main()
