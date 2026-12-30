"""Recordings are written here byte by byte, with one planted fault each."""
import sqlite3
import struct

import json
import pytest
import yaml

from rosmedic import bag, view

LIDAR, IMU, SCAN, TF = "sensor_msgs/msg/PointCloud2", "sensor_msgs/msg/Imu", "sensor_msgs/msg/LaserScan", "tf2_msgs/msg/TFMessage"
T0 = 1_700_000_000.0


def cdr_header(stamp, frame):
    raw = frame.encode() + b"\0"
    return struct.pack("<iII", int(stamp), round((stamp % 1) * 1e9), len(raw)) + raw


def stamped(stamp, frame):
    return b"\0\1\0\0" + cdr_header(stamp, frame) + b"\0" * 64


def tf(stamp, *links):
    body = struct.pack("<I", len(links))
    pad = lambda b, n: b + b"\0" * (-len(b) % n)  # noqa: E731
    for parent, child in links:
        body = pad(body, 4) + cdr_header(stamp, parent)
        raw = child.encode() + b"\0"
        body = pad(body, 4) + struct.pack("<I", len(raw)) + raw
        body = pad(body, 8) + struct.pack("<7d", 0, 0, 0, 0, 0, 0, 1)
    return b"\0\1\0\0" + body


def write(folder, rows, qos=""):
    folder.mkdir()
    (folder / "metadata.yaml").write_text("x: 1\n")
    db = sqlite3.connect(folder / "a.db3")
    db.execute("CREATE TABLE topics(id INTEGER PRIMARY KEY, name TEXT, type TEXT, serialization_format TEXT, offered_qos_profiles TEXT)")
    db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, topic_id INTEGER, timestamp INTEGER, data BLOB)")
    ids = {}
    for name, kind, when, data in rows:
        if name not in ids:
            ids[name] = len(ids) + 1
            db.execute("INSERT INTO topics VALUES(?,?,?,?,?)", (ids[name], name, kind, "cdr", qos))
        if data is not None:
            db.execute("INSERT INTO messages(topic_id, timestamp, data) VALUES(?,?,?)", (ids[name], int(when * 1e9), data))
    db.commit()
    db.close()
    return folder


def robot(lidar_shift=0.0, lidar_frame="lidar", skip=lambda t: False, links=(("odom", "base_link"), ("base_link", "lidar"), ("base_link", "imu")), seconds=10):
    rows = []
    for i in range(seconds * 100):
        t = T0 + i * 0.01
        rows.append(("/imu", IMU, t + 0.001, stamped(t, "imu")))
        if i % 10 == 0:
            if not skip(t - T0):
                rows.append(("/points", LIDAR, t + 0.02, stamped(t + lidar_shift, lidar_frame)))
            rows.append(("/tf", TF, t + 0.001, tf(t, *links)))
    return rows


def rules(folder):
    return {f.rule for f in bag.check(bag.load(folder))}


def test_good_recording_has_no_findings(tmp_path):
    folder = write(tmp_path / "b", robot())
    assert bag.check(bag.load(folder)) == []
    assert bag.load(folder).frames == {"odom", "base_link", "lidar", "imu"}


@pytest.mark.parametrize("rule,change", [
    ("clock-offset", dict(lidar_shift=0.2)), ("clock-offset", dict(lidar_shift=-0.9)), ("topic-dropout", dict(skip=lambda t: 4 < t < 5.5)),
    ("topic-stopped", dict(skip=lambda t: t > 6)), ("frame-unknown", dict(lidar_frame="velodyne")),
    ("frames-disconnected", dict(links=(("odom", "base_link"), ("base_link", "imu"), ("mount", "lidar")))),
    ("frame-two-parents", dict(links=(("odom", "base_link"), ("base_link", "lidar"), ("base_link", "imu"), ("odom", "lidar"))))])
def test_planted_faults(tmp_path, rule, change):
    assert rules(write(tmp_path / "b", robot(**change))) == {rule}


def test_measured_offset_is_right(tmp_path):
    (f,) = bag.check(bag.load(write(tmp_path / "b", robot(lidar_shift=0.25))))
    assert "0.230 s ahead" in f.title and "/points" in f.title


def test_silent_topic_zero_and_backward_stamps(tmp_path):
    rows = robot() + [("/scan", SCAN, T0, None)] + [("/cam", IMU, T0 + i * 0.1, stamped(0, "imu")) for i in range(90)]
    rows += [("/odd", IMU, T0 + i * 0.1, stamped(T0 + i * 0.1 - 0.05 * (i % 2) * 3, "imu")) for i in range(95)]
    assert {"topic-silent", "stamp-zero", "stamp-backwards"} <= rules(write(tmp_path / "b", rows))


def test_missing_metadata_and_damage(tmp_path):
    folder = write(tmp_path / "b", robot())
    (folder / "metadata.yaml").unlink()
    assert rules(folder) == {"bag-metadata-missing"}
    data = (folder / "a.db3").read_bytes()
    (folder / "a.db3").write_bytes(data[:len(data) // 2])
    try:
        assert "bag-damaged" in rules(folder)
    except bag.BagError as err:
        assert "damaged" in str(err)
    with pytest.raises(bag.BagError, match="no .db3"):
        bag.load(tmp_path / "nothing")


def test_mcap_gives_the_same_result(tmp_path):
    writer_module = pytest.importorskip("mcap.writer")
    folder = tmp_path / "m"
    folder.mkdir()
    (folder / "metadata.yaml").write_text("x: 1\n")
    with open(folder / "a.mcap", "wb") as out:
        writer = writer_module.Writer(out, chunk_size=50_000)
        writer.start(profile="ros2", library="test")
        ids = {}
        for name, kind, when, data in robot(lidar_shift=0.25):
            if name not in ids:
                ids[name] = writer.register_channel(name, "cdr", writer.register_schema(kind, "ros2msg", b""), {"offered_qos_profiles": "- reliability: best_effort\n"})
            writer.add_message(ids[name], int(when * 1e9), data, int(when * 1e9))
        writer.finish()
    recording = bag.load(folder)
    assert [f.rule for f in bag.check(recording)] == ["clock-offset"] and not recording.topics["/points"].reliable
    whole = (folder / "a.mcap").read_bytes()
    for part in (0.9, 0.4, 0.001):  # cut off, as after a power loss
        (folder / "a.mcap").write_bytes(whole[:int(len(whole) * part)])
        try:
            cut = bag.load(folder)
            assert part > 0.1 and len(cut.topics["/imu"].times) > 900 * part - 100
            assert cut.broken and "bag-damaged" in {f.rule for f in bag.check(cut)}
        except bag.BagError as err:
            assert "cut off" in str(err)


def test_views_use_the_recorded_frame_and_qos(tmp_path):
    folder = write(tmp_path / "b", robot(lidar_shift=0.3), qos="- history: 1\n  depth: 5\n  reliability: 2\n  durability: 2\n")
    recording = bag.load(folder)
    sources, frame = view.from_bag(recording)
    assert frame == "odom"
    files = view.write(tmp_path / "v", sources, frame, {"/points"})
    config = yaml.safe_load(files[0].read_text())["Visualization Manager"]
    cloud = next(d for d in config["Displays"] if d["Class"].endswith("PointCloud2"))
    assert config["Global Options"]["Fixed Frame"] == "odom" and cloud["Topic"]["Reliability Policy"] == "Best Effort" and cloud["Name"] == "! /points"
    assert yaml.safe_load(files[0].read_text())["Window Geometry"]["QMainWindow State"].startswith("000000ff")  # or the panels hide the 3D view
    layout = json.loads(files[1].read_text())

    def leaves(node):
        return [node] if isinstance(node, str) else leaves(node["first"]) + leaves(node["second"])
    assert sorted(leaves(layout["layout"])) == sorted(layout["configById"])
