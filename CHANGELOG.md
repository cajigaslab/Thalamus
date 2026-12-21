# Changelog

This changelog summarizes notable, user-facing changes per release.  It is curated
from the project's commit history; the canonical list of releases and downloadable
wheels lives on the [Releases page](https://github.com/cajigaslab/Thalamus/releases).

Thalamus uses `MAJOR.MINOR.PATCH` versions.  Releases are produced automatically, so
some patch versions contain only build/CI or internal changes and are omitted below.

## 1.0.x

### 1.0.70 — 2026-12-14
- Windows source builds need Clang 22 or newer: the MSVC 14.52 STL (Visual Studio
  2026 18.12) rejects older Clang.  `prepare.py` installs LLVM 22.1.8 when the Clang it
  finds is older.
- `prepare.py` extracts NASM, pkg-config-lite and CMake with Python instead of
  PowerShell's `Expand-Archive`, which could fail silently and leave a tool missing.

### 1.0.65 — 2026-11-10
- `thalamus.registry` gives up with a `TimeoutError` if it can't connect within
  `-t/--timeout` seconds (default 1) instead of waiting forever.
- Task controller orchestration runs `python` / `python3` commands with the
  controller's own interpreter (and virtual environment) rather than the first
  Python on the `PATH`.

### 1.0.64 — 2026-11-09
- Task controller: the control window's status bar shows a Running / Stopping /
  Stopped indicator.
- Task controller: a task error now stops the controller after the trial instead of
  clearing the run queue, so execution can resume once the problem is fixed.
- Remote task executors can call `set_used_values` and `set_behav_result` to record
  trial data, and report failures with `TaskResult.error` (shown in the Task Error
  dialog).
- A node whose type has no factory (e.g. a plugin that failed to load) is switched to
  `NONE` instead of crashing Thalamus.
- *Load Reward Schedule* accepts CSVs with a byte order mark and single-column files.

### 1.0.60 — 2026-10-26
- Plugin API version 153: `events_connect` / `log_connect` / `message_disconnect`
  deliver every event and log message to a plugin, `log` sends plugin text to the
  Thalamus log, `build_type` / `thalamus_version` / `commit` report the build, and
  `image_node_version` / `text_node_version` / `mocap_node_version` report the host's
  node struct versions.
- Analog, image, text and motion-capture messages carry `time` and `remote_time` (the
  message's time on the Thalamus that first produced it, through `REMOTE` nodes); plugins
  read it with `remote_time_ns`, and STORAGE2 records it.
- New `FLAC` analog encoding (enum only, like `Opus`).  `MPEG1` image data passes
  through nodes.
- `REMOTE` publishes its Ping and Bytes Per Second measurements without stale channel
  data, encoded packets or remote time from the previous message.


### 1.0.55 — 2026-10-12
- Plugin API version 143: `node_request` lets a plugin send a JSON request to another
  node and receive the response (or a `Destroyed` / `Dropped` status) on the main
  thread, exactly once.
- `python -m thalamus.av_muxer` now muxes `H264` and `VP9` video and `Opus` audio as
  well as `MPEG4` and `AAC`, places audio from each record's time and `encoded_count`,
  starts both tracks at the first video frame, and skips frames before the first
  keyframe.  Recordings whose encoded audio records have no packets are rejected.
- Encoded analog and image messages are now timed by when their data was acquired
  (an encoded audio message's time is that of the last sample in its packets), and an
  encoded image message holds exactly one coded packet.

### 1.0.53 — 2026-10-08
- New `H264` and `VP9` image formats and an `Opus` analog encoding exist as enum
  values only (in the `Image` and `AnalogResponse` protos and in `plugin.h`):
  Thalamus passes such streams through nodes, gRPC and `REMOTE`, and STORAGE2 records
  them as-is, but it has no H.264/VP9/Opus codec of its own, so `hydrate`, the record
  reader, STORAGE and the image viewer treat them as unsupported.  Plugins such as
  thalamus-contrib's `MEDIA_CONVERTER` encode and decode them.
- Windows: fixed plugin DLL loading being affected by the
  `NoDefaultCurrentDirectoryInExePath` environment variable.

### 1.0.50 — 2026-10-07
- **H.264 encoding binary (opt-out).**  At startup `thalamus.pipeline` and
  `thalamus.task_controller` download Cisco's OpenH264 library into `~/.thalamus` in
  the background, for thalamus-contrib's H.264 encoding.  Opt out in
  *Preferences > H264* (the dialog also shows Cisco's attribution and license).
  Opting out deletes the binary and stops the download from then on; a running
  Thalamus keeps encoding until it is restarted.
- Perfetto traces (`--trace`) are now flushed every second, so a crashed or killed
  Thalamus keeps nearly all of its trace.
- `thalamus.task_controller` now accepts `-C` / `--contrib` (as `thalamus.pipeline`
  already did, which also gained the `-C` short form).
- New `python -m thalamus.av_muxer` tool, which muxes a recorded MPEG4 video node and
  AAC audio node into an mp4 without re-encoding.

### 1.0.49 — 2026-10-07
- **Mixed-format analog data.**  An analog message can now carry channels of
  different sample types (double, 16-bit, 32-bit, unsigned 64-bit) and
  encoded audio (`AAC`) together.  The gRPC `analog` stream still sends scaled
  doubles by default; set `native_formats` on the `AnalogRequest` to get each channel
  in its own format (`Span.format`).  STORAGE2 records channels natively when analog
  compression is off, and `hydrate` reads the new format field.
- **Blob modality.**  New `blob` data (arbitrary bytes plus a MIME type and stream
  number) that plugins can produce and STORAGE2 records.
- Node requests can address a node by `NodeSelector` (name, type, or both) instead of
  only by name, and `node_request` responses gained `PARSE_ERROR` and `BAD_SELECTOR`
  statuses.
- **Plugin API (now version 142)**: new `ThalamusBlobNode`, analog `buffer`,
  `encoding`, `format`, `encoded_count` and `channels_changed` accessors, plus
  `thalamus_get_node_version` / `thalamus_get_analog_node_version` exports,
  `analog_node_version`, `trace_event_begin_static` and `state_root`.  The old
  `node_channels_changed*` functions are deprecated no-ops.
- Windows source builds copy `native.pdb` next to `native.exe` unless the build
  backend's `ci` option is given.

### 1.0.47 — 2026-09-29
- **gRPC TLS / mutual TLS.** `python -m thalamus.pipeline`,
  `python -m thalamus.task_controller`, `thalamus.image_viewer`,
  `thalamus.eye_calibration`, the native pipeline and the .NET sidecar all accept
  `--cert`, `--key`, `--ca` and `--server-name`, so multi-machine rigs
  (`REMOTE`, `RUNNER2`) can use authenticated, encrypted gRPC.  With TLS enabled the
  gRPC servers bind to all interfaces automatically (no `--open` needed).  The
  HTTP/WebSocket server, which has no authentication, now **always** binds to
  `127.0.0.1`, even with `--open`.
- **Plugin API (now version 139):**
  - **Breaking (C source):** `plugin.h` no longer needs C++ -- the
    `ThalamusStateType`, `ThalamusStateAction` and `ThalamusImageFormat` enumerators
    are now prefixed (e.g. `ThalamusImageFormat_Gray`, `ThalamusStateType_Dict`), and
    `plugin.h` can be included from plain C.  Rename enumerators in plugin code.
  - New `ThalamusNodeFactory.create2` (selected by an exported
    `thalamus_get_node_factory_version()`), which passes the plugin the host's node
    handle.
  - New off-main-thread signaling: `node_offmain_signaler_create` /
    `_destroy` / `_block` / `_unblock` / `_ready`, replacing hand-rolled
    synchronization when a plugin node signals `ready` from its own thread.
  - New `dialog_show` (info/warn/error/fatal message boxes in the UI) and
    `state_remove_at_name` / `state_remove_at_index`.
  - `ThalamusImageFormat` gained `NV12`, `BGR`, `MJPEG`, `MPEG1`, `MPEG4`, `Gray16` and
    `RGB16`; the `Image` proto message gained `NV12`, `BGR` and `MJPEG`.
- STORAGE2 can now record image streams that are already compressed (`MPEG1`,
  `MPEG4`) without re-encoding them, and several bugs with the newer image formats
  were fixed.
- Setting *View* on an image node now opens the Python image viewer only for node
  types that opt in (`FFMPEG`, `VIDEO`, `DISTORTION`, `GENICAM`, `REMOTE`, `ARUCO`).
  Other image nodes -- including plugin-provided ones -- are expected to render their
  own view instead of getting a second, Python-side viewer.
- Fixed a crash when switching a node from `PUPIL` to `WAVE`: `WAVE` read its
  `Frequency` from the node root, which a previous `PUPIL` config could define.
- Fixed thread-safety issues in the image viewer and the pupil node.
- `--ext` modules may now return `pathlib.Path` objects from `library()`.

### 1.0.42 — 2026-08-28
- Fixed a bug where cancelling a task running on a remote executor (`--remote-executor`)
  didn't actually stop it: cancellation now notifies the remote executor so it stops
  the in-flight task instead of continuing to run in the background.
- Fixed STORAGE2 corruption when recording planar image formats (`YUYV422`,
  `YUV420P`, `YUVJ420P`, `RGB16`) — the chroma/luma byte strides were wrong for
  some formats.
- `thalamus.dataframe` no longer emits empty columns for channels that received
  no data during a recording.
- macOS: fixed the packaged distribution failing to find a Vulkan driver by
  bundling MoltenVK's ICD alongside the app and pointing the loader at it.

### 1.0.41 — 2026-08-24
- **Behavior change:** the task controller's gRPC servers (and the native
  pipeline process) now bind to `127.0.0.1` only by default. Pass `--open` to
  bind `0.0.0.0` as before — for example when a `REMOTE`/`RUNNER2` node on
  another machine needs to reach this instance.
- Windows: the task controller now checks that the .NET 8 ASP.NET Core runtime
  is installed before launching the C# sidecar process, showing a one-time
  install prompt instead of crashing when it's missing.
- Plugin API: added functions to build detached state values
  (`state_make_dict`/`state_make_list`), write state/list entries with a
  completion callback, and open/drive an SDL window from a plugin.
- OCULOMATIC's rendering was rewritten in C++ so it stays live through UI
  stalls, and the image viewer gained RGB source support alongside grayscale.

### 1.0.37 — 2026-07-31
- OCULOMATIC recenter requests are now written to the pipeline log as
  `Oculomatic Recenter` events, so recordings capture exactly when the operator
  recentered during a session.

### 1.0.36 — 2026-07-27
- Plugins can now use Vulkan directly: the C API exposes the host's Vulkan
  instance/device/queue (with a lock around queue submission) so a plugin can
  render into its own surface.
- Misc Vulkan/SDL fixes in the image viewer (a `VK_KHR_portability_enumeration`
  fallback, SDL event polling consolidated into a single loop, deferred
  `SDL_Quit` until shutdown).

### 1.0.35 — 2026-07-24
- **Breaking (plugins):** a plugin's node-factory entry point must now be
  exported as `thalamus_get_node_factories` (previously `get_node_factories`);
  a plugin still exporting the old name will fail to load.
- Added an optional `thalamus_teardown` library-level hook plugins can export
  for cleanup at pipeline shutdown.
- Fixed a shutdown hang when the pipeline had zero live nodes.

### 1.0.34 — 2026-07-24
- Fixed a SpikeGLX node bug where streaming ran concurrently with heartbeats,
  causing NOOP/FETCH responses to become intermingled and misread; also fixed
  a shutdown hang.
- macOS: fixed a missing QuartzCore framework dependency for the Vulkan
  loader.

### 1.0.32 — 2026-07-20
- `python -m thalamus.pipeline` gained `--no-gpu` to disable GPU/Vulkan
  rendering (falls back to software rendering).
- The pipeline's gRPC server now has reflection enabled, so generic clients
  (`grpcurl`, `grpcui`) can introspect it without the `.proto` files.
- `ThalamusAPI` gained a `version` field plugins can check for capability
  availability.
- Plugin nodes can now register an optional `predrop` hook to run
  asynchronous cleanup before being torn down or replaced (signaling
  completion via `node_predrop_ready`).
- Fixed `connect channels changed` to be a no-op on non-analog nodes.

### 1.0.31 — 2026-07-15
- Added `--wait-for-pipeline` to `thalamus.task_controller`, to wait for
  something else to launch the data pipeline instead of spawning it itself.
- PUPIL node: added `Frequency` (frame rate) and `Jitter (Pixels)` parameters.
- `wait_for_hold` gained a `blink_resets` option (restart the full hold
  duration on any blink); fixed a race in `wait_for` where it could return a
  stale re-evaluation of its condition instead of the value that actually
  satisfied the wait.
- Fixed analog data injected before its target node exists being dropped
  instead of buffered and delivered once the node appears.

### 1.0.28 — 2026-07-02
- ARUCO: added multi-camera fusion (`Sources`), a `layout` board type for
  markers that aren't on a regular grid, per-board quality metrics, an
  annotated debug image, and a wand-calibration mode.
- `thalamus.record_reader2` gained real argument parsing (`-n/--node` filter,
  `-s/--stats` for a live count summary instead of per-record printing);
  added a `thalamus.video_writer` CLI entry point to extract a node's image
  stream to video.

### 1.0.27 — 2026-06-30
- Added the JOYSTICK and SERIAL_TOUCH_SCREEN nodes (a serial-connected
  analog joystick, and a raw serial touch controller source).
- `wait_for` / `wait_for_hold` / `wait_for_dual_hold` now accept `None` for
  their timeout/blink-duration arguments to wait indefinitely; the
  `stimulator` context manager is currently disabled (a no-op) -- tasks
  delivering stimulation should drive `do_stimulation()` directly.

### 1.0.26 — 2026-06-29
- **Breaking (plugins):** the plugin C API no longer uses raw C strings --
  every `char*` parameter/return value is now a `ThalamusCharSpan`. Existing
  plugins need to be ported.
- TOUCH_SCREEN gained a `Null Threshold` parameter to detect "no touch"
  readings.
- DISTORTION gained a `Framerate` parameter to throttle its output frame
  rate.
- Fixed a crash when cancelling chessboard-based calibration/board
  generation.

### 1.0.24 — 2026-06-24
- Loading a task cluster that references an unregistered task type now shows
  an "Unknown Task" dialog instead of crashing the control window.

### 1.0.22 — 2026-06-16
- Eye calibration: added target presets (8 Targets / 4 Targets On Axes / 4
  Targets On Corners) and a Recenter button; the Projective model fit no
  longer includes an offset/bias term (the raw origin now always maps
  exactly to the screen origin).
- An unhandled exception inside a task's `run` now clears the run queue and
  shows a "Task Error" dialog with the traceback, instead of propagating
  silently.

### 1.0.20 — 2026-06-12
- Eye calibration: added a grid overlay showing how the fitted model warps
  eye coordinates across the field, a bolder highlight for the selected
  saccade target, and a more compact operator-window layout with an
  "Unfocused" reminder overlay.

### 1.0.19 — 2026-06-11
- Eye calibration: nudged/added Angular Scaling notches now survive a
  re-Fit instead of being overwritten; Fixation Radius, Saccade Radius, and
  Reward (ms) are now persisted with the configuration; added a
  diagonal-lines/circle reticle to the operator view.  Fixed extrapolation
  beyond a pin's outermost notch (both in the calibrator and at task
  runtime).
- Fixed "Save As" proceeding with an empty file name instead of aborting
  when the user cancelled the file dialog.

### 1.0.18 — 2026-06-10
- STORAGE and STORAGE2 now default to compressing video (H264/MPEG-4) for
  newly created nodes; uncheck "Compress Video" if you need raw, lossless
  frames.
- Eye calibration: added an Eye Opacity slider for the gaze-trace overlay.
- Python packaging now depends on `pandas` and `pyarrow` (required by
  `thalamus.dataframe`).

### 1.0.17 — 2026-06-09
- Eye calibration: implemented notches for the Angular Scaling model,
  letting gaze scale vary with eccentricity along a direction, not just by
  direction.
### 1.0.16 — 2026-06-08
- Eye calibration: finished polar interpolation in Angular Scaling mode, added a
  default scaling parameter, tooltips, and a reward node with hold parameters;
  further undo/redo improvements.
- Plugins can now read analog data from other nodes, inject analog with a callback
  interface, and pass requests through to other nodes (e.g. OCULOMATIC device
  queries) without blocking shutdown.
- Fixed the task-controller undo/redo stack being lost on *Clear*, and the saving of
  decorated task source (now resolved with ``functools.wraps`` / ``inspect.unwrap``).
- ``ObservableCollection`` fixes (parent detachment on replacement; insert no longer
  overwrites following values).
- Documentation: full visual redesign, the official brain/circuit logo, and the
  node/example coverage from the 1.0.15 docs overhaul.

### 1.0.15 — 2026-06-02
- Eye calibration: added undo/redo.
- Fixed an OCULOMATIC crash when the X/Y gain was a floating-point value.
- Added a `registry` module for editing Thalamus state.

### 1.0.14 — 2026-06-01
- Recordings now save the build type, git commit, and git version tag; each task is
  copied into the output directory the first time it executes in a recording.
- Eye calibration moved into its own module, with point nudging and pinned-point
  drawing in the angular-scaling view.
- Angular scaling can now scale X and Y independently, with a crosshair overlay.
- Added a projective-model calibrator and a code switch to toggle between the
  OpenGL and regular Qt task widgets.
- OCULOMATIC now tracks the pupil with doubles instead of ints.
- Plugins can now read analog data from other nodes.
- Fixed a duplicate-observer bug that could cause clients to receive duplicate
  delete events, and fixed restoring the pipeline/task-controller window geometry.

### 1.0.12 — 2026-05-18
- `.NET` bindings are now built in CI.
- The NIDAQ integration loads any version of `libnidaqmx.so`.
- `DataFrameBuilder` gained an option to warn (instead of raising) on inconsistent
  sample intervals.

### 1.0.5 — 2026-05-04
- Added an HTTP 1.1 + WebSocket interface.
- Added Emscripten (WebAssembly) build support.
- Added node sorting and filtering in the UI.
- Added the SAMPLE_MONITOR node (with a configurable interval) for watching node
  sample rates.
- Added an "About Thalamus" dialog showing build info, and a sequence number to
  `StorageRecord`.
- Added the `thalamus.video_writer` module and `get_paths` on `MultiVideoReader`.
- Added the CECI stimulation extension.
- Added pthread policy/priority configuration on Linux.

### 1.0.1 — 2026-04-07
- Rewrote and hardened the Rust API (pattern-matching state API, generic
  `on_change` callbacks, safer plugin surface).
- Plugin multithreading; plugin data exchange now uses pointers, with error-message
  access from plugins.
- Added a Go node demo and finished the `EXT_SERIAL` node (reads from a pty).
- Fixed PyQt6 compatibility issues and a freeze when creating a log stream.
- `VideoWriter` can use a custom FFmpeg invocation.

### 1.0.6–1.0.11, 1.0.13 — 2026-05
- Build, packaging, and CI fixes (Windows/macOS/Linux toolchains, clang/LLVM
  version handling, CMake Python-executable option, `asyncio.run` startup).

## 0.3.x and earlier

The 0.3.x series and earlier predate this curated changelog.  See the
[Releases page](https://github.com/cajigaslab/Thalamus/releases) for the full tag
history and downloadable builds.
