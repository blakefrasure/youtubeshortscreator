from pathlib import Path
from abc import ABC, abstractmethod
from typing import Optional, Literal, List
from ffmpeg.nodes import Stream
from shorts_creator.assets.fonts import get_font_path
from pysubs2 import SSAFile, SSAEvent, SSAStyle, Alignment, Color
from shorts_creator.domain.models import YouTubeShortWithSpeech
from shorts_creator.pipeline.video_cutter import merge_and_pad_segments


class VideoEffect(ABC):

    @abstractmethod
    def apply(self, video_stream: Stream) -> list[Stream]:
        pass


class IncreaseVideoSpeedEffect(VideoEffect):
    def __init__(self, speed_factor: float, fps: int):
        self.speed_factor = speed_factor
        self.fps = fps

    def apply(self, video_stream: Stream) -> list[Stream]:
        v = video_stream.video
        a = video_stream.audio
        v = v.filter("setpts", f"PTS/{self.speed_factor}")
        a = a.filter("atempo", self.speed_factor)
        v = v.filter("fps", fps=self.fps)
        v = v.filter("format", "yuv420p")
        return [a, v]


class VideoRatioConversionEffect(VideoEffect):
    def __init__(self, target_w: int, target_h: int):
        self.target_w = target_w
        self.target_h = target_h

    def apply(self, video_stream: Stream) -> list[Stream]:
        v = video_stream.video
        a = video_stream.audio

        # Calculate target aspect ratio for comparison in filter expressions
        target_ratio = self.target_w / self.target_h

        v = v.filter(
            "scale",
            f"if(gt(iw/ih,{target_ratio}),{self.target_w},-1)",
            f"if(gt(iw/ih,{target_ratio}),-1,{self.target_h})",
        )
        v = v.filter(
            "pad", self.target_w, self.target_h, "(ow-iw)/2", "(oh-ih)/2", "black"
        )

        return [v, a]


class VideoRatioCropEffect(VideoEffect):
    def __init__(self, target_w: int, target_h: int, crop_x_percent: int = 50):
        self.target_w = target_w
        self.target_h = target_h
        self.crop_x_percent = crop_x_percent

    def apply(self, video_stream: Stream) -> list[Stream]:
        v = video_stream.video
        a = video_stream.audio

        target_ratio = self.target_w / self.target_h

        # Calculate horizontal crop offset based on the percent (0 to 100)
        crop_x_expression = f"(iw-out_w)*{self.crop_x_percent/100.0}"

        # Center crop horizontally based on expression and vertically in the center
        v = v.filter(
            "crop",
            f"if(gt(iw/ih,{target_ratio}),ih*{target_ratio},iw)",
            f"if(gt(iw/ih,{target_ratio}),ih,iw/{target_ratio})",
            crop_x_expression,
            "(ih-out_h)/2"
        )
        # Scale to final target width and height
        v = v.filter("scale", self.target_w, self.target_h)

        return [v, a]


class TextEffect(VideoEffect):
    def __init__(
        self,
        text: str,
        text_align: Literal["top", "bottom"],
        font_size: Optional[int] = None,
        font_color: str = "white",
        font_name: str = "roboto-bold",
        target_w: int = 1080,
        target_h: int = 1920,
    ):
        self.text = text
        self.text_align = text_align
        # Set default font sizes based on alignment (matching original implementation)
        self.font_size = font_size or (65 if text_align == "top" else 51)
        self.font_color = font_color
        self.font_path = str(get_font_path(font_name))
        self.target_w = target_w
        self.target_h = target_h

    def _calculate_y_position(self) -> int:
        """Calculate Y position based on text alignment and black bar information"""
        if self.text_align == "top":
            return 300
        else:
            return self.target_h - 400

    def apply(self, video_stream: Stream) -> list[Stream]:
        v = video_stream.video
        a = video_stream.audio

        y_position = self._calculate_y_position()

        # Add text with shadow effect (similar to original implementation)
        # First add black shadow
        v = v.filter(
            "drawtext",
            text=self.text,
            fontfile=self.font_path,
            fontsize=self.font_size,
            fontcolor="black",
            x="(w-text_w)/2+2",
            y=f"{y_position}+2",
            alpha="0.8",
        )

        # Then add main text with border
        v = v.filter(
            "drawtext",
            text=self.text,
            fontfile=self.font_path,
            fontsize=self.font_size,
            fontcolor=self.font_color,
            x="(w-text_w)/2",
            y=str(y_position),
            borderw=3,
            bordercolor="black",
        )

        return [v, a]


class PixelateFilterStartVideoEffect(VideoEffect):
    def __init__(
        self, pixelation_level: int = 20, duration: float = 1.0, steps: int = 10
    ):
        self.pixelation_level = pixelation_level
        self.duration = duration
        self.steps = steps  # Number of pixelation steps for gradual decrease

    def apply(self, video_stream: Stream) -> list[Stream]:
        import ffmpeg

        v = video_stream.video
        a = video_stream.audio

        # Simple approach: apply pixelation to the entire video, then trim segments
        # This avoids dimension mismatch issues by keeping all operations on the same base

        # Get the first segment (pixelated start)
        v_pixelated = (
            v.filter(
                "scale", f"iw/{self.pixelation_level}", f"ih/{self.pixelation_level}"
            )
            .filter(
                "scale",
                f"iw*{self.pixelation_level}",
                f"ih*{self.pixelation_level}",
                flags="neighbor",
            )
            .filter("trim", start=0, end=self.duration)
            .filter("setpts", "PTS-STARTPTS")
        )

        # Get the remaining part (normal quality)
        v_normal = v.filter("trim", start=self.duration).filter(
            "setpts", "PTS-STARTPTS"
        )

        # Concatenate the two parts
        v = ffmpeg.concat(v_pixelated, v_normal, v=1, a=0)

        return [v, a]


class BlurFilterStartVideoEffect(VideoEffect):
    def __init__(self, blur_strength: int = 20, duration: float = 1.0, steps: int = 10):
        self.blur_strength = blur_strength
        self.duration = duration
        self.steps = steps  # Number of blur steps for gradual decrease

    def apply(self, video_stream: Stream) -> list[Stream]:
        import ffmpeg

        v = video_stream.video
        a = video_stream.audio

        # Create gradual blur decrease by creating multiple segments with different blur levels
        step_duration = self.duration / self.steps
        segments = []

        for i in range(self.steps):
            start_time = i * step_duration
            end_time = (i + 1) * step_duration

            # Calculate blur strength for this step (decreases linearly)
            blur_for_step = self.blur_strength * (1 - i / self.steps)

            # Apply blur first, then trim to avoid frame timing issues
            if blur_for_step > 0:
                # Apply blur to the entire video, then trim the segment
                segment = (
                    v.filter("boxblur", blur_for_step)
                    .filter("trim", start=start_time, end=end_time)
                    .filter("setpts", "PTS-STARTPTS")
                )
            else:
                # No blur for this segment, just trim
                segment = v.filter("trim", start=start_time, end=end_time).filter(
                    "setpts", "PTS-STARTPTS"
                )

            segments.append(segment)

        # Add the remaining part of the video (after blur duration) without blur
        remaining_part = v.filter("trim", start=self.duration).filter(
            "setpts", "PTS-STARTPTS"
        )
        segments.append(remaining_part)

        # Concatenate all segments with proper frame alignment
        v = ffmpeg.concat(*segments, v=1, a=0).filter("fps", fps=30)

        return [v, a]


class AudioNormalizationEffect(VideoEffect):
    def __init__(self, target_lufs: float = -14.0, peak_limit: float = -1.0):
        """
        Audio normalization effect for YouTube Shorts standards.

        Args:
            target_lufs: Target loudness in LUFS (-14.0 is YouTube standard)
            peak_limit: Peak limiter in dBFS (-1.0 prevents clipping)
        """
        self.target_lufs = target_lufs
        self.peak_limit = peak_limit

    def apply(self, video_stream: Stream) -> list[Stream]:
        v = video_stream.video
        a = video_stream.audio

        a = a.filter(
            "loudnorm",
            I=str(self.target_lufs),
            LRA="7.0",
            tp=str(self.peak_limit),
        )

        a = a.filter(
            "acompressor",
            threshold="0.1",
            ratio="3",
            attack="5",
            release="50",
            makeup="2",
        )

        a = a.filter("highpass", f="80")

        a = a.filter(
            "deesser",
            i="0.1",
            m="0.5",
            f="0.5",
            s="o",
        )

        return [v, a]


class CaptionsEffect(VideoEffect):
    def __init__(
        self,
        youtube_short: YouTubeShortWithSpeech,
        output_dir: Path,
        short_index: int | str,
        font_name: Optional[str] = None,
        font_size: Optional[int] = None,
        font_color: tuple[int, int, int] = (255, 255, 255),
        outline_color: tuple[int, int, int] = (0, 0, 0),
        outline_width: float = 5,
        margin_bottom: int = 250,
        max_chars_per_line: int = 20,
        alignment: Alignment = Alignment.BOTTOM_CENTER,
        target_w: int = 1080,
        target_h: int = 1920,
        highlight_color: Optional[tuple[int, int, int]] = None,
        dim_color: tuple[int, int, int] = (255, 255, 255),
        max_words_per_line: Optional[int] = None,
        debug: bool = False,
    ):
        import os

        # Exposed environment variables for user configuration (classic Shorts styling)
        self.font_name = font_name or os.getenv("YOUTUBE_SHORTS_CAPTIONS_FONT_NAME", "roboto-bold")
        self.font_size = font_size or int(os.getenv("YOUTUBE_SHORTS_CAPTIONS_FONT_SIZE", "75"))
        self.max_words_per_line = max_words_per_line or int(os.getenv("YOUTUBE_SHORTS_CAPTIONS_MAX_WORDS_PER_LINE", "3"))

        self.font_color = font_color
        self.outline_color = outline_color
        self.outline_width = outline_width
        self.margin_bottom = margin_bottom
        self.max_chars_per_line = max_chars_per_line
        self.alignment = alignment
        self.target_w = target_w
        self.target_h = target_h

        # Determine active highlight color (can be disabled by setting to 'white')
        highlight_env = os.getenv("YOUTUBE_SHORTS_CAPTIONS_HIGHLIGHT_COLOR", "yellow").lower()
        if highlight_env in ("white", "none", "no"):
            self.highlight_color = (255, 255, 255)
        elif highlight_env == "green":
            self.highlight_color = (0, 255, 0)
        else: # yellow or custom
            self.highlight_color = highlight_color or (255, 255, 0)

        self.dim_color = dim_color
        self.youtube_short = youtube_short
        self.output_path = output_dir / f"short_{short_index}_captions.ass"
        self.debug = debug

    def _create_word_highlight(self, words: List[str], highlight_idx: int) -> str:
        if highlight_idx >= len(words):
            return " ".join(words)

        yellow = f"{self.highlight_color[2]:02X}{self.highlight_color[1]:02X}{self.highlight_color[0]:02X}"
        white = f"{self.dim_color[2]:02X}{self.dim_color[1]:02X}{self.dim_color[0]:02X}"

        result_words = []
        for i, word in enumerate(words):
            if i == highlight_idx:
                result_words.append(f"{{\\c&H{yellow}&}}{word}{{\\c&H{white}&}}")
            else:
                result_words.append(word)

        return f"{{\\c&H{white}&}}" + " ".join(result_words)

    def _calculate_word_timings(
        self, text: str, start_time: float, end_time: float
    ) -> List[tuple[str, float, float]]:
        words = text.split()
        if not words:
            return []

        duration = end_time - start_time
        word_duration = duration / len(words)
        timings = []
        current_time = start_time

        for word in words:
            timings.append((word, current_time, current_time + word_duration))
            current_time += word_duration

        return timings

    def _create_style(self) -> SSAStyle:
        return SSAStyle(
            fontname=self.font_name,
            fontsize=self.font_size,
            primarycolor=Color(
                r=self.font_color[0], g=self.font_color[1], b=self.font_color[2], a=0
            ),
            outlinecolor=Color(
                r=self.outline_color[0],
                g=self.outline_color[1],
                b=self.outline_color[2],
                a=0,
            ),
            outline=self.outline_width,
            shadow=0,
            alignment=self.alignment,
            marginv=self.margin_bottom,
            bold=True,
            encoding=1,
        )

    def _generate_ass_file(self):
        subs = SSAFile()
        subs.info["Title"] = self.youtube_short.title
        subs.info["PlayResX"] = str(self.target_w)
        subs.info["PlayResY"] = str(self.target_h)
        subs.styles["CaptionsStyle"] = self._create_style()

        for segment in self.youtube_short.speech:
            if not segment.text.strip():
                continue

            start_time = max(0.0, segment.start_time - self.youtube_short.start_time)
            end_time = max(
                start_time + 0.1, segment.end_time - self.youtube_short.start_time
            )

            processed_text = segment.text.strip().capitalize()

            word_timings = self._calculate_word_timings(
                processed_text, start_time, end_time
            )
            words = processed_text.split()

            lines = [
                words[i : i + self.max_words_per_line]
                for i in range(0, len(words), self.max_words_per_line)
            ]
            for i in range(len(lines)):
                line = lines[i]
                for j in range(len(line)):
                    word_idx = i * self.max_words_per_line + j
                    _, word_start, word_end = word_timings[word_idx]
                    highlighted_text = self._create_word_highlight(line, j)
                    subs.append(
                        SSAEvent(
                            start=int(word_start * 1000),
                            end=int(word_end * 1000),
                            text=highlighted_text,
                            style="CaptionsStyle",
                        )
                    )

        subs.save(str(self.output_path), encoding="utf-8")

    def apply(self, video_stream: Stream) -> list[Stream]:
        self._generate_ass_file()

        v = video_stream.video
        a = video_stream.audio
        v = v.filter("subtitles", str(self.output_path))
        return [v, a]


class SilenceRemovalEffect(VideoEffect):
    def __init__(
        self,
        speech_segments: list,
        start_time: float,
        end_time: float,
        padding: float,
    ):
        self.speech_segments = speech_segments
        self.start_time = start_time
        self.end_time = end_time
        self.padding = padding

    def apply(self, video_stream: Stream) -> list[Stream]:
        import ffmpeg
        import logging
        log = logging.getLogger(__name__)

        log.info("Applying silence removal (jump cuts) after effects and captions")
        active_ranges = merge_and_pad_segments(
            self.speech_segments, self.start_time, self.end_time, padding=self.padding
        )

        clips = []
        for start, end in active_ranges:
            rel_start = max(0.0, start - self.start_time)
            rel_end = max(0.1, end - self.start_time)
            duration = rel_end - rel_start

            v_seg = (
                video_stream.video
                .filter("trim", start=rel_start, duration=duration)
                .filter("setpts", "PTS-STARTPTS")
            )
            a_seg = (
                video_stream.audio
                .filter("atrim", start=rel_start, duration=duration)
                .filter("asetpts", "PTS-STARTPTS")
            )
            clips.extend([v_seg, a_seg])

        merged = ffmpeg.concat(*clips, v=1, a=1).node
        return [merged[0], merged[1]]
