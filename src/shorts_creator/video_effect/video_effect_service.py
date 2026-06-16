from pathlib import Path
from shorts_creator.video_effect.video_effect import VideoEffect
from shorts_creator.video_effect.strategies import VideoEffectsStrategy
from shorts_creator.settings.settings import AppSettings
from logging import getLogger
from shorts_creator.domain.models import YouTubeShortWithSpeech
import ffmpeg

log = getLogger(__name__)


def _create_file_name(
    video_name: str, video_ext: str, effect: VideoEffect, index: int
) -> str:
    return f"{video_name}_{effect.__class__.__name__}_{index}.{video_ext}"


def _write_output_video(
    video_streams: list[ffmpeg.nodes.Stream],
    output_file: Path,
    debug: bool,
):
    out_kwargs = {
        "vcodec": "libx264",
        "acodec": "aac",
        "video_bitrate": "5M",
        "audio_bitrate": "192k",
        "ar": 48000,
        "pix_fmt": "yuv420p",
        "preset": "fast",
        "force_key_frames": "0:00:00.000",
        "bf": 0,
        "g": 30 * 2,
        "movflags": "+faststart",
        "muxpreload": 0,
        "muxdelay": 0,
        "x264-params": "scenecut=0:open_gop=0:ref=1",
    }
    ffmpeg.output(*video_streams, str(output_file), **out_kwargs).run(
        overwrite_output=True,
        quiet=not debug,
    )


def _delete_old_files(old_video_files: list[Path]):
    for file in old_video_files:
        try:
            file.unlink()
        except Exception as e:
            log.warning(f"Failed to delete old video file {file}: {e}")


def apply_effects(
    short: YouTubeShortWithSpeech,
    settings: AppSettings,
    video_path: Path,
    strategy: VideoEffectsStrategy,
    output_dir: Path,
    short_index: int = 0,
) -> Path:
    video_name, video_ext = video_path.name.split(".")

    curr_video_path = video_path
    
    effects = strategy.create_effects(
        short=short,
        speed_factor=settings.speed_factor,
        data_dir=output_dir,
        short_index=short_index,
        remove_silence=settings.remove_silence,
        remove_silence_padding=settings.remove_silence_padding,
        debug=settings.debug,
    )

    output_file = None
    old_video_files = []

    for i, effect in enumerate(effects):
        if output_file is not None:
            old_video_files.append(output_file)
        log.debug(f"Applying effect: {effect.__class__.__name__} to {curr_video_path}")
        video_stream = ffmpeg.input(str(curr_video_path), fflags="+genpts")
        output_file = output_dir / _create_file_name(video_name, video_ext, effect, i)
        video_stream = effect.apply(video_stream)
        _write_output_video(video_stream, output_file, settings.debug)
        curr_video_path = output_file

    if not settings.debug:
        _delete_old_files(old_video_files)

    return curr_video_path
