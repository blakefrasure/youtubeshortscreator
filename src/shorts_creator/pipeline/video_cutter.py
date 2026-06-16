import logging
import ffmpeg
from pathlib import Path
from shorts_creator.domain.models import YouTubeShortWithSpeech, Speech

log = logging.getLogger(__name__)


def merge_and_pad_segments(
    speech_segments: list,
    video_start: float,
    video_end: float,
    padding: float = 0.15,
) -> list[tuple[float, float]]:
    """Get active speech ranges, pad them by 0.15s, and merge any overlaps."""
    raw_ranges = []
    for seg in speech_segments:
        start_t = getattr(seg, "start_time", None)
        if start_t is None and isinstance(seg, dict):
            start_t = seg.get("start_time")
        
        end_t = getattr(seg, "end_time", None)
        if end_t is None and isinstance(seg, dict):
            end_t = seg.get("end_time")
            
        if start_t is None or end_t is None:
            continue
            
        start = max(video_start, start_t - padding)
        end = min(video_end, end_t + padding)
        if start < end:
            raw_ranges.append((start, end))
            
    if not raw_ranges:
        return [(video_start, video_end)]
        
    # Merge overlapping/touching ranges
    raw_ranges.sort(key=lambda x: x[0])
    merged_ranges = []
    current_start, current_end = raw_ranges[0]
    for start, end in raw_ranges[1:]:
        if start <= current_end:
            current_end = max(current_end, end)
        else:
            merged_ranges.append((current_start, current_end))
            current_start, current_end = start, end
    merged_ranges.append((current_start, current_end))
    
    return merged_ranges


def create_subtitle_file(
    speech: Speech, start_time: float, end_time: float, output_path: Path
) -> Path:
    """(Deprecated) Subtitle SRT creation. Unused in current pipeline."""
    srt_path = output_path.with_suffix(".srt")
    try:
        with open(srt_path, "w", encoding="utf-8") as f:
            pass
    except Exception:
        pass
    return srt_path


def cut_video_segment_with_effects(
    input_video: Path,
    output_video: Path,
    start_time: float,
    end_time: float,
    debug: bool,
    speech_segments: list = None,
    remove_silence: bool = False,
    remove_silence_padding: float = 0.05,
) -> Path:
    """Cut a clean video segment, optionally stripping silences (jump cuts)."""
    try:
        output_video.parent.mkdir(parents=True, exist_ok=True)
        input_stream = ffmpeg.input(str(input_video))

        if remove_silence and speech_segments:
            log.info(f"Cutting video with silence removal (jump cuts) for {output_video.name}")
            active_ranges = merge_and_pad_segments(speech_segments, start_time, end_time, padding=remove_silence_padding)
            
            clips = []
            for start, end in active_ranges:
                duration = end - start
                v_seg = input_stream.video.filter("trim", start=start, duration=duration).filter("setpts", "PTS-STARTPTS")
                a_seg = input_stream.audio.filter("atrim", start=start, duration=duration).filter("asetpts", "PTS-STARTPTS")
                clips.extend([v_seg, a_seg])
            
            # Concatenate speech segments
            merged = ffmpeg.concat(*clips, v=1, a=1).node
            video = merged[0]
            audio = merged[1]
        else:
            # Accurate cut of single continuous segment
            duration = end_time - start_time
            video = input_stream.video.filter(
                "trim", start=start_time, duration=duration
            ).filter(
                "setpts", "PTS-STARTPTS"
            )
            audio = input_stream.audio.filter(
                "atrim", start=start_time, duration=duration
            ).filter(
                "asetpts", "PTS-STARTPTS"
            )

        output_stream = ffmpeg.output(
            video,
            audio,
            str(output_video),
            vcodec="libx264",
            acodec="aac",
            movflags="+faststart",
        )

        ffmpeg.run(output_stream, overwrite_output=True, quiet=not debug)
        return output_video

    except ffmpeg.Error as e:
        log.error(
            f"FFmpeg error: stdout={e.stdout.decode() if e.stdout else ''}, stderr={e.stderr.decode() if e.stderr else ''}"
        )
        raise
    except Exception as e:
        log.error(f"Error cutting video: {e}")
        raise


def create_short_video(
    input_video: Path,
    short: YouTubeShortWithSpeech,
    output_dir: Path,
    short_index: int,
    debug: bool,
    refresh: bool,
    remove_silence: bool = False,
    remove_silence_padding: float = 0.05,
    suffix: str = "",
) -> Path:
    """Create an enhanced short video from a YouTubeShort analysis result."""
    output_filename = (
        f"short_{short_index + 1}_{short.start_time:.0f}s-{short.end_time:.0f}s{suffix}.mp4"
    )
    output_path = output_dir / output_filename

    if output_path.exists() and not refresh:
        log.debug(f"Short video already exists, skipping: {output_path}")
        return output_path

    return cut_video_segment_with_effects(
        input_video=input_video,
        output_video=output_path,
        start_time=short.start_time,
        end_time=short.end_time,
        debug=debug,
        speech_segments=short.speech,
        remove_silence=remove_silence,
        remove_silence_padding=remove_silence_padding,
    )
