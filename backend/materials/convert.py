"""Single-use, offline converter. Only the worker opens uploaded bytes or starts FFmpeg."""
from __future__ import annotations

import datetime
import json
import math
import os
import subprocess
import sys
import zipfile
from pathlib import Path

from backend.download_names import download_filename
from backend.ffmpeg import ffmpeg_path
from .artwork import StudioError

OUTPUTS = {'gif': '.gif', 'apple': '.zip', 'android': '.jpg', 'samsung': '.jpg', 'mp4': '.mp4',
           'png': '.png', 'wallpaper': '.zip', 'original': '.mp4', 'pair': '.zip'}
MAX_OUTPUT = 256 << 20
MAX_PIXELS = 16_777_216


def options(body):
    mode = body.get('mode')
    if not isinstance(mode, str) or mode not in OUTPUTS:
        raise StudioError('请选择有效的输出格式。')

    def number(key, default, low, high, *, integer=False):
        value = body.get(key, default)
        if type(value) not in ((int,) if integer else (float, int)) or not low <= value <= high:
            raise StudioError(f'参数 {key} 需要在 {low} 到 {high} 之间。')
        return value

    default = 4 if mode == 'gif' else 6 if mode == 'mp4' else 3
    length = number('duration', default, 0.1, 30 if mode == 'mp4' else 12 if mode == 'gif' else 5)
    speed = number('speed', 1, 0.5, 2)
    if length / speed > (30 if mode == 'mp4' else 12 if mode == 'gif' else 5):
        raise StudioError('降速后的片段过长，请缩短所选范围。')
    return dict(mode=mode, start=number('start', 0, 0, 21600), duration=length, speed=speed,
                width=number('width', 480 if mode == 'gif' else 1080, 64, 800 if mode == 'gif' else 1920, integer=True),
                fps=number('fps', 12 if mode == 'gif' else 24, 1, 24 if mode == 'gif' else 30, integer=True),
                square=body.get('square') is True, sound=body.get('sound') is True,
                cover=number('cover', 0, 0, length), suffix=body.get('suffix', ''))


def _ffmpeg(args, *, stdin=None):
    binary = ffmpeg_path()
    if not binary:
        raise StudioError('服务器缺少 FFmpeg，暂时无法转换。')
    command = [binary, '-hide_banner', '-loglevel', 'error', '-nostdin', '-y', '-max_alloc', '100663296',
               '-filter_threads', '1', '-filter_complex_threads', '1', *args]
    def spawn():
        return subprocess.Popen(command, stdin=stdin or subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
    if not sys.platform.startswith('linux') or __name__ != '__main__':
        return spawn()
    # Distro FFmpeg maps many shared libraries. Its virtual footprint can exceed 600 MiB
    # without resident use approaching that figure. Change limits in this single-use,
    # single-threaded child only, never in the HTTP service or a threaded preexec_fn.
    import resource
    previous = resource.getrlimit(resource.RLIMIT_AS)
    data = resource.getrlimit(resource.RLIMIT_DATA)
    try:
        resource.setrlimit(resource.RLIMIT_AS, (896 << 20, previous[1]))
        resource.setrlimit(resource.RLIMIT_DATA, (256 << 20, data[1]))
        return spawn()
    finally:
        resource.setrlimit(resource.RLIMIT_AS, previous)
        resource.setrlimit(resource.RLIMIT_DATA, data)


def _run(args, output):
    with _ffmpeg([*args, '-threads', '1', '-fs', str(MAX_OUTPUT), str(output)]) as process:
        if process.wait() or not output.is_file() or output.stat().st_size < 16:
            raise StudioError('无法解码所选片段，请确认文件可播放、起点在视频内，或换用较小的文件。')
        if output.stat().st_size >= MAX_OUTPUT:
            raise StudioError('转换结果过大，请缩短视频或降低尺寸。')


def _input(path, fmt, start=0, duration=None):
    # Select the demuxer from file signatures. No URL inputs, devices, playlists, scripts or sidecar references.
    args = ['-protocol_whitelist', 'file', '-threads', '1', '-max_pixels', str(MAX_PIXELS), '-f', fmt]
    if fmt == 'mov':
        args += ['-enable_drefs', '0', '-use_absolute_path', '0']
    if start:
        args += ['-ss', f'{start:.6f}']
    if duration:
        args += ['-t', f'{duration:.6f}']
    return [*args, '-i', str(path)]


def _image_input(source, directory, opts):
    """Decode timed WebP/APNG/GIF frames incrementally, including transparency."""
    from PIL import Image
    target = directory / 'frames.mkv'
    with Image.open(source, formats=['GIF', 'PNG', 'WEBP', 'JPEG']) as image:
        width, height = image.size
        if width * height > MAX_PIXELS or max(width, height) > 16384 or source.stat().st_size > 48 << 20:
            raise StudioError('动图或图片过大，请提供较小的文件。')
        if image.format == 'PNG' and image.info.get('default_image'):
            image.seek(1)
        size = min(opts['width'], 1440)
        factor = min(1, size / max(width, height))
        shape = max(1, round(width * factor)), max(1, round(height * factor))
        fps = 30
        args = ['-protocol_whitelist', 'pipe', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-s', f'{shape[0]}x{shape[1]}',
                '-framerate', str(fps), '-i', 'pipe:0', '-an', '-threads', '1', '-c:v', 'ffv1', '-level', '3',
                '-fs', str(MAX_OUTPUT), str(target)]
        start = opts['start']
        end = start + (1 / fps if opts['mode'] == 'png' else opts['duration'])
        elapsed, written = 0.0, 0
        with _ffmpeg(args, stdin=subprocess.PIPE) as process:
            with process.stdin as pipe:
                for index in range(1200):
                    if (index + 1) * width * height > 360_000_000:
                        raise StudioError('动图总像素量过大，请缩短所选片段。')
                    image.load()
                    ms = image.info.get('duration')
                    delay = min(10, max(0.01, float(ms or 100) / 1000))
                    if not index and not getattr(image, 'is_animated', False):
                        delay = end
                    elapsed += delay
                    until = min(end, elapsed)
                    count = max(0, math.ceil((until - start) * fps - 1e-6) - written)
                    if count:
                        frame = image.convert('RGBA')
                        if frame.size != shape:
                            frame = frame.resize(shape, Image.Resampling.LANCZOS)
                        raw = frame.tobytes()
                        for _ in range(count):
                            pipe.write(raw)
                        written += count
                    if elapsed >= end:
                        break
                    try:
                        image.seek(image.tell() + 1)
                    except EOFError:
                        break
                else:
                    raise StudioError('动图帧数过多，请选择较短的片段。')
            if process.wait() or not written or target.stat().st_size >= MAX_OUTPUT:
                raise StudioError('无法生成动图片段，请检查起点或减小输出尺寸。')
    return _input(target, 'matroska')


def _prepare(source, directory, opts):
    with source.open('rb') as fp:
        head = fp.read(768)
    if head[4:8] in (b'ftyp', b'moov', b'wide', b'mdat', b'styp'):
        fmt = 'mov'
    elif head.startswith(b'\x1aE\xdf\xa3'):
        fmt = 'matroska'
    elif head.startswith(b'RIFF') and head[8:12] == b'AVI ':
        fmt = 'avi'
    elif len(head) >= 377 and head[0] == head[188] == head[376] == 0x47:
        fmt = 'mpegts'
    elif opts['mode'] not in ('original', 'pair') and (head.startswith((b'GIF87a', b'GIF89a', b'\x89PNG\r\n\x1a\n', b'\xff\xd8\xff'))
                                                    or head[:4] == b'RIFF' and head[8:12] == b'WEBP'):
        return _image_input(source, directory, opts)
    else:
        raise StudioError('文件不是可识别的视频或图片，请选择 MP4、MOV、WebM、GIF、WebP、PNG 或 JPEG。')
    if opts['mode'] in ('original', 'pair'):
        return _input(source, fmt)
    return _input(source, fmt, opts['start'], None if opts['mode'] == 'png' else opts['duration'])


def _gif(inputs, directory, filters, result):
    # Two sequential reads prevent a split/palettegen graph from buffering every frame in RAM.
    palette = directory / 'palette.png'
    _run([*inputs, '-an', '-vf', filters + ',palettegen=stats_mode=diff:reserve_transparent=1',
          '-frames:v', '1', '-update', '1'], palette)
    graph = f'[0:v]{filters}[frames];[frames][1:v]paletteuse=dither=bayer:bayer_scale=3:diff_mode=rectangle[out]'
    _run([*inputs, *_input(palette, 'png_pipe'), '-an', '-filter_complex', graph, '-map', '[out]', '-loop', '0'], result)


def _photo(directory, video, result, opts, identifier):
    from . import livephoto
    from PIL import Image, ImageOps
    jpeg = directory / 'cover.jpg'
    stamp = opts['cover'] / opts['speed']
    if opts['mode'] == 'pair':
        with Image.open(directory / 'paired', formats=['JPEG', 'PNG', 'WEBP']) as image:
            if image.width * image.height > MAX_PIXELS:
                raise StudioError('配对封面尺寸过大。')
            ImageOps.exif_transpose(image).convert('RGB').save(jpeg, 'JPEG', quality=96)
    else:
        _run([*_input(video, 'mov', stamp), '-frames:v', '1', '-an', '-q:v', '2', '-update', '1'], jpeg)
    now = datetime.datetime.now().strftime('%Y:%m:%d %H:%M:%S')
    livephoto.write_jpeg_identifier(jpeg, identifier, date=now)
    if identifier:
        if livephoto.read_jpeg_identifier(jpeg) != identifier or not livephoto.mov_has_identifier(video, identifier):
            raise StudioError('实况照片配对标识校验失败。')
        with zipfile.ZipFile(result, 'w', compression=zipfile.ZIP_STORED) as archive:
            stem = download_filename(opts.get('title'), '')
            archive.write(jpeg, stem + '.JPG')
            archive.write(video, stem + '.MOV')
    else:
        livephoto.write_motion_photo(jpeg, video, result, round(stamp * 1_000_000), samsung=opts['mode'] == 'samsung')


def convert(directory, opts):
    mode = opts['mode']
    source = directory / 'input'
    if mode == 'wallpaper':
        from .wallpaper import extract
        try:
            extract(source, directory, opts['suffix'])
        except ValueError as error:
            if str(error).startswith(('壁纸', '包中', '纹理', '暂不支持', '没有可提取', '不是可识别')):
                raise StudioError(str(error)[:120]) from None
            raise
        return directory / 'assets.zip'
    inputs = _prepare(source, directory, opts)
    result = directory / ('result' + OUTPUTS[mode])
    size, fps, speed = opts['width'], opts['fps'], opts['speed']
    crop = "crop='min(iw,ih)':'min(iw,ih)'," if opts['square'] else ''
    resize = (crop + f"scale='min(iw,{size})':'min(ih,{size})':force_original_aspect_ratio=decrease:"
              "force_divisible_by=2:flags=lanczos,setsar=1")
    filters = f'setpts=(PTS-STARTPTS)/{speed},fps={fps}:round=up,{resize}'
    if mode == 'gif':
        _gif(inputs, directory, filters, result)
    elif mode == 'png':
        _run([*inputs, '-map', '0:v:0', '-an', '-frames:v', '1', '-vf', resize, '-update', '1'], result)
    else:
        from . import livephoto
        identifier = livephoto.new_identifier() if mode in ('apple', 'pair') else None
        video = result if mode in ('mp4', 'original') else directory / ('clip.mov' if identifier else 'clip.mp4')
        args = [*inputs, '-map', '0:v:0', '-map_metadata', '-1', '-map_chapters', '-1']
        if mode in ('original', 'pair'):
            args += ['-c:v', 'copy', '-t', '300']
        else:
            args += ['-vf', filters + ',format=yuv420p', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18',
                     '-refs', '1', '-bf', '0', '-x264-params', 'rc-lookahead=5:threads=1']
        if opts['sound'] and mode != 'original':
            args += ['-map', '0:a:0?', '-c:a', 'aac', '-ac', '2', '-b:a', '128k']
            if speed != 1 and mode != 'pair':
                args += ['-af', f'atempo={speed}']
        else:
            args += ['-an']
        if identifier:
            args += ['-metadata', f'com.apple.quicktime.content.identifier={identifier}', '-movflags', '+faststart+use_metadata_tags']
        else:
            args += ['-movflags', '+faststart']
        _run(args, video)
        if video != result:
            _photo(directory, video, result, opts, identifier)
    if result.stat().st_size > MAX_OUTPUT:
        raise StudioError('结果过大，请选择更小的尺寸。')
    return result


def main():
    directory = Path(sys.argv[1])
    os.umask(0o077)
    if sys.platform.startswith('linux'):
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (150, 160))
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT + (1 << 20),) * 2)
        # Leave room for FFmpeg's shared objects. Its heap and frame allocations are separately bounded.
        resource.setrlimit(resource.RLIMIT_AS, (352 << 20, 1024 << 20))
    try:
        opts = json.loads((directory / 'options.json').read_text(encoding='utf-8'))
        convert(directory, opts)
    except StudioError as error:
        (directory / 'error.txt').write_text(str(error), encoding='utf-8')
        return 1
    except (MemoryError, OverflowError):
        (directory / 'error.txt').write_text('文件超出轻量服务器的处理能力，请选择较小的文件。', encoding='utf-8')
        return 1
    except Exception:
        (directory / 'error.txt').write_text('文件损坏、格式不受支持或片段超出范围，请检查后重试。', encoding='utf-8')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
