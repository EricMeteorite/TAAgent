"""Cold-reopen the saved widget and sample real Slate output in Play In Editor."""

import math
from pathlib import Path
import struct
import time
import traceback
import zlib

import unreal as ue


def png(file, width, height, pixels):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    stride = width * 4
    scan = b"".join(b"\0" + pixels[y * stride:(y + 1) * stride] for y in range(height))
    file.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">2I5B", width, height, 8, 6, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(scan)) + chunk(b"IEND", b""))


def pixels(world, component, size):
    rt = component.get_render_target()
    if not rt:
        raise RuntimeError("No Slate render target")
    colors = ue.RenderingLibrary.read_render_target(world, rt)
    if len(colors) != size[0] * size[1]:
        raise RuntimeError(f"Read back {len(colors)} pixels for {size}")
    return bytes(channel for c in colors for channel in (c.r, c.g, c.b, c.a))


def difference(base, frame):
    return sum(max(abs(base[i+j] - frame[i+j]) for j in range(4)) > 3 for i in range(0, len(base), 4))


def instances(component):
    cache = ue.new_object(ue.NiagaraSimCache)
    ue.NiagaraSimCacheFunctionLibrary.capture_niagara_sim_cache_immediate(
        cache, ue.NiagaraSimCacheCreateParameters(), component)
    if cache.get_num_frames() < 1:
        return None
    counts = [len(cache.read_position_attribute("Position", name, False, 0)) for name in cache.get_emitter_names()]
    return sum(counts) if counts else None


def material_stats(mapping):
    result = {}
    for package in sorted(set(mapping.values())):
        st = ue.MaterialEditingLibrary.get_statistics(ue.load_asset(package))
        keys = ("num_pixel_shader_instructions", "num_samplers", "num_pixel_texture_samples")
        row = {k: st.get_editor_property(k) for k in keys}
        result[package] = row if any(row.values()) else None
    return result


def start(request, write):
    level = ue.get_editor_subsystem(ue.LevelEditorSubsystem)
    editor = ue.get_editor_subsystem(ue.UnrealEditorSubsystem)
    profile = request["preview_platform"]
    if profile:
        picker = ue.get_default_object(ue.EditorSubsystemBlueprintLibrary)
        options = [str(s) for s in picker.call_method("GetPreviewPlatformOptions")]
        if profile not in options:
            write({"status": "unverified", "reason": f"Preview platform unavailable: {profile}", "available": options})
            return
        ue.EditorSubsystemBlueprintLibrary.set_preview_platform(profile)
    size = request["size"]
    state = {"phase": "mount", "started": time.monotonic(), "frames": [], "peak": 0}
    result = {"preview_platform": profile or "editor_default", "size": size, "frames": state["frames"],
              "system": request["system"], "widget": request["widget"]}
    out = Path(request["frames_dir"])
    out.mkdir()
    expected = request["mapping"]
    reference = request.get("reference")
    tree_class = ue.load_class(None, "/Script/UMG.WidgetTree")
    from native_author import parameter_snapshot
    for package, values in request.get("material_snapshots", {}).items():
        if parameter_snapshot(ue.load_asset(package)) != values:
            write({"status": "unverified", "reason": "Cold material parameter read-back differs: " + package})
            return

    def finish(status, reason=None):
        result["status"] = status
        if reason:
            result["reason"] = reason
        write(result)
        ue.unregister_slate_post_tick_callback(state["handle"])
        level.editor_request_end_play()
        ue.EditorPythonScripting.set_keep_python_script_alive(False)

    def mount(world, pc, bp, override=None):
        ui = ue.get_default_object(ue.WidgetLibrary).call_method("Create", (world, bp.generated_class(), pc))
        tree = next(t for t in ue.ObjectIterator(tree_class) if t.get_outer() == ui)
        fx = ue.find_object(tree, "Effect")
        if not isinstance(fx, ue.NiagaraSystemWidget):
            raise RuntimeError("The saved Niagara root is missing on the runtime widget")
        system = fx.get_editor_property("niagara_system_reference")
        if not system or system.get_outermost().get_name() != request["system"]:
            raise RuntimeError("The cold-reopened Niagara reference differs")
        actual = {a.get_outermost().get_name(): b.get_outermost().get_name()
                  for a, b in fx.get_editor_property("material_remap_list").items() if a and b}
        if actual != expected:
            raise RuntimeError(f"Saved material remaps differ: {actual}")
        if override:
            fx.set_editor_property("material_remap_list", {ue.load_asset(a): ue.load_asset(b) for a, b in override.items()})
        fx.set_visibility(ue.SlateVisibility.COLLAPSED)
        component = pc.call_method("AddComponentByClass", (ue.WidgetComponent.static_class(), True, ue.Transform(), False))
        component.set_draw_size(ue.Vector2D(*size))
        component.set_tick_when_offscreen(True)
        component.set_widget(ui)
        component.request_render_update()
        return ui, fx, component

    def tick(delta):
        try:
            if time.monotonic() - state["started"] > 180:
                raise RuntimeError("Timed out waiting for PIE phase " + state["phase"])
            world = editor.get_game_world()
            if not world:
                return
            now = ue.GameplayStatics.get_time_seconds(world)
            if state["phase"] == "mount":
                pc = ue.GameplayStatics.get_player_controller(world, 0)
                if not pc:
                    return
                bp = ue.load_asset(request["widget"])
                mounts = [mount(world, pc, bp)]
                if reference:
                    mounts.append(mount(world, pc, bp, reference))
                state.update(phase="baseline", mounts=mounts, next=now + 0.4)
                result["pie_world"] = world.get_path_name()
                return
            if now < state["next"]:
                return
            mounts = state["mounts"]
            if state["phase"] == "baseline":
                if not all(c.get_render_target() for _, _, c in mounts):
                    return
                state["bases"] = [pixels(world, c, size) for _, _, c in mounts]
                for _, fx, c in mounts:
                    fx.set_visibility(ue.SlateVisibility.HIT_TEST_INVISIBLE)
                    fx.activate_system(True)
                    c.request_render_update()
                state.update(phase="samples", origin=now, next=now + 0.03)
                return
            frames = [pixels(world, c, size) for _, _, c in mounts]
            changed = [difference(b, f) for b, f in zip(state["bases"], frames)]
            comp = mounts[0][1].get_niagara_component()
            if not comp or comp.get_asset().get_outermost().get_name() != request["system"]:
                raise RuntimeError("The active runtime Niagara component has the wrong asset")
            row = {"seconds": round(now - state["origin"], 3), "visible_pixels": changed[0],
                   "particles": instances(comp)}
            if reference:
                row.update(reference_pixels=changed[1], different_pixels=difference(frames[0], frames[1]))
            state["frames"].append(row)
            if changed[0] > state["peak"]:
                state["peak"] = changed[0]
                png(out / "peak.png", *size, frames[0])
                if reference:
                    png(out / "reference.png", *size, frames[1])
            if len(state["frames"]) < request["samples"]:
                state["next"] = state["origin"] + len(state["frames"]) * request["duration"] / (request["samples"] - 1)
                return
            counts = [r["particles"] for r in state["frames"] if r["particles"] is not None]
            result.update(peak_visible_pixels=state["peak"], sampled_peak_particles=max(counts, default=None),
                          peak_changed_fraction=round(state["peak"] / math.prod(size), 6))
            try:
                result["editor_material_statistics"] = material_stats(expected)
            except Exception as exc:
                result["material_statistics_unavailable"] = str(exc)
            if not state["peak"] or not any(counts):
                finish("unverified", "Visible Slate pixels and live particles were not both observed")
                return
            if reference:
                rows = state["frames"]
                total = sum(max(r["visible_pixels"], r["reference_pixels"]) for r in rows)
                fraction = sum(r["different_pixels"] for r in rows) / max(1, total)
                result["reference_sample_difference_fraction"] = round(fraction, 6)
                if not any(r["reference_pixels"] for r in rows) or fraction > request["reference_tolerance"]:
                    finish("needs_review", "The sampled effect differs from the project's material-remap reference")
                    return
            finish("verified")
        except Exception:
            finish("unverified", traceback.format_exc())

    ue.EditorPythonScripting.set_keep_python_script_alive(True)
    state["handle"] = ue.register_slate_post_tick_callback(tick)
    level.editor_request_begin_play()
