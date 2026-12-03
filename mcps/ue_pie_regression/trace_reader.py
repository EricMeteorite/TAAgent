"""Read UE's little-endian Win64 Object channel (transport 4, protocol 7).

The layouts follow TraceLog/Detail/Protocols/Protocol{5,6,7}.h, ObjectTrace.cpp
and the Win64 vectorized FTransform. No project classes or engine DLLs are used.
"""

import hashlib
import math
import struct
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class ObjectTrace:
    sha256: str
    size: int
    objects: dict = field(default_factory=dict)
    classes: dict = field(default_factory=dict)
    worlds: dict = field(default_factory=dict)
    ticks: dict = field(default_factory=lambda: defaultdict(list))
    transforms: dict = field(default_factory=lambda: defaultdict(list))
    end_cycles: dict = field(default_factory=dict)


@dataclass
class EventType:
    name: str
    flags: int
    fixed_size: int
    fields: list


INTEREST = {"Object", "Type", "World", "RecordingInfo", "ObjectTransform", "ObjectLifetimeEnd2"}


def _lz4(data, expected):
    result = bytearray()
    pos = 0

    def length(n):
        nonlocal pos
        if n == 15:
            while True:
                b = data[pos]
                pos += 1
                n += b
                if b != 255:
                    break
        return n

    while pos < len(data):
        token = data[pos]
        pos += 1
        n = length(token >> 4)
        if pos + n > len(data) or len(result) + n > expected:
            raise ValueError("Invalid LZ4 literal length")
        result.extend(data[pos:pos + n])
        pos += n
        if pos == len(data):
            break
        distance, = struct.unpack_from("<H", data, pos)
        pos += 2
        n = length(token & 15) + 4
        if not 0 < distance <= len(result) or n + len(result) > expected:
            raise ValueError("Invalid LZ4 match")
        begin = len(result) - distance
        if n <= distance:
            result.extend(result[begin:begin + n])
        else:
            pattern = result[begin:]
            result.extend((pattern * ((n + distance - 1) // distance))[:n])
    if len(result) != expected:
        raise ValueError("LZ4 decoded size mismatch")
    return result


def _threads(data):
    if data[:4] == b"2CRT":
        pos = 6 + struct.unpack_from("<H", data, 4)[0]
    elif data[:4] == b"ECRT":
        pos = 4
    else:
        raise ValueError("Missing Unreal trace header")
    if data[pos:pos + 2] != bytes((4, 7)):
        raise ValueError("Expected UE trace transport 4 and protocol 7")
    pos += 2
    threads = defaultdict(bytearray)
    while pos < len(data):
        size, flags = struct.unpack_from("<HH", data, pos)
        if size < 4 or pos + size > len(data):
            raise ValueError("Truncated or invalid transport packet")
        tid = flags & 0x3fff
        payload = data[pos + 4:pos + size]
        pos += size
        if tid == 0x3fff:
            continue
        if flags & 0x8000:
            expanded, = struct.unpack_from("<H", payload)
            payload = _lz4(payload[2:], expanded)
        threads[tid].extend(payload)
    return threads


def _framed(stream):
    """Declaration and important streams use explicit payload lengths."""
    pos = 0
    while pos < len(stream):
        uid, size = struct.unpack_from("<HH", stream, pos)
        pos += 4
        if pos + size > len(stream):
            raise ValueError("Truncated framed record")
        yield uid, stream[pos:pos + size]
        pos += size


def _definitions(stream):
    definitions = {}
    for uid, raw in _framed(stream):
        if uid != 0:
            raise ValueError("Unexpected type declaration record")
        eid, count, flags, logger_len, event_len = struct.unpack_from("<HBBBB", raw)
        pos = 6 + 8 * count
        logger = raw[pos:pos + logger_len].decode()
        pos += logger_len
        name = raw[pos:pos + event_len].decode()
        pos += event_len
        fields = []
        fixed_size = 0
        for i in range(count):
            family, offset, raw_size, code, n = struct.unpack_from("<BxHHBB", raw, 6 + i * 8)
            if family not in (0, 1, 2):
                raise ValueError("Unknown trace field family")
            if family == 2:
                code, n = n, 0
            size = raw_size if family == 0 else 1 << (code & 3)
            fields.append((raw[pos:pos + n].decode(), offset, size, code))
            fixed_size += size
            pos += n
        if pos > len(raw) or any(offset + size > fixed_size for _, offset, size, _ in fields):
            raise ValueError("Invalid trace field declaration")
        target = name if logger == "Object" and name in INTEREST else ""
        definitions[eid] = EventType(target, flags, fixed_size, fields)
    if not definitions:
        raise ValueError("No event declarations")
    return definitions


def _values(schema, fixed, aux):
    values = {}
    for i, (key, offset, width, code) in enumerate(schema.fields):
        if i in aux:
            payload = aux[i]
            if key in ("Path", "Name"):
                values[key] = payload.decode("utf-16-le").rstrip("\0")
            elif key == "Transform":
                if len(payload) != 96 or code != 0xc3:
                    raise ValueError("Unsupported FTransform layout (expected Win64 12 doubles)")
                transform = struct.unpack("<12d", payload)
                values["world_rotation"] = list(transform[:4])
                values["world_location"] = list(transform[4:7])
                values["world_scale"] = list(transform[8:11])
        elif width:
            raw = fixed[offset:offset + width]
            if key in ("RecordingTime", "ElapsedTime"):
                values[key], = struct.unpack("<d", raw)
                if not math.isfinite(values[key]):
                    raise ValueError(f"Invalid {key} in trace")
            else:
                values[key] = int.from_bytes(raw, "little", signed=key == "PIEInstanceId")
    return values


def _events(stream, definitions):
    stack = []
    pos = 0
    while pos < len(stream):
        start = pos
        first = stream[pos]
        if first & 1:
            uid = struct.unpack_from("<H", stream, pos)[0] >> 1
            pos += 2
        else:
            uid = first >> 1
            pos += 1
        if uid == 1:  # Auxiliary data for the innermost event.
            packed, = struct.unpack_from("<I", stream, start)
            pos = start + 4 + (packed >> 13)
            if not stack or pos > len(stream):
                raise ValueError("Incomplete or orphan auxiliary data")
            if stack[-1] is not None:
                idx = (packed >> 8) & 31
                stack[-1][2].setdefault(idx, bytearray()).extend(stream[start + 4:pos])
        elif uid == 3:
            entry = stack.pop()
            if entry is not None:
                schema, fixed, aux = entry
                yield schema.name, _values(schema, fixed, aux)
        elif uid < 16:
            pos += {4: 0, 5: 0, 6: 8, 7: 8, 8: 7, 9: 7}[uid]
        else:
            schema = definitions[uid]
            if not schema.flags & 4:  # 24-bit event serial unless NoSync
                pos += 3
            end = pos + schema.fixed_size
            if end > len(stream):
                raise ValueError("Truncated trace event")
            entry = (schema, stream[pos:end], {}) if schema.name else None
            pos = end
            if schema.flags & 2:
                stack.append(entry)
            elif entry:
                yield schema.name, _values(*entry)
    if pos != len(stream) or stack:
        raise ValueError("Truncated trace thread stream")


def read_trace(path):
    """Return actual objects, ownership, PIE world ticks and transform samples."""
    data = Path(path).read_bytes()
    trace = ObjectTrace(hashlib.sha256(data).hexdigest(), len(data))
    try:
        threads = _threads(data)
        definitions = _definitions(threads.pop(0, b""))
        # In this protocol the Object channel uses normal events. Validate the
        # cached/important stream too, so a damaged capture cannot pass silently.
        for uid, _ in _framed(threads.pop(1, b"")):
            if uid not in definitions:
                raise ValueError("Unknown important event")
            if definitions[uid].name:
                raise ValueError("Unsupported important Object event")
        lookup = {"Object": trace.objects, "Type": trace.classes, "World": trace.worlds}
        for stream in threads.values():
            for kind, values in _events(stream, definitions):
                if kind in lookup:
                    table = lookup[kind]
                    oid = values["Id"]
                    if oid in table and values != table[oid]:
                        raise ValueError(f"Conflicting {kind} records for object ID {oid}")
                    table[oid] = values
                elif kind == "ObjectTransform":
                    trace.transforms[values["Id"]].append(values)
                elif kind == "RecordingInfo":
                    trace.ticks[values["WorldId"]].append(values)
                elif kind == "ObjectLifetimeEnd2":
                    trace.end_cycles[values["Id"]] = values["Cycle"]
    except (IndexError, KeyError, struct.error, UnicodeError) as exc:
        raise ValueError(f"Incomplete or unsupported Unreal trace: {exc}") from exc
    return trace
