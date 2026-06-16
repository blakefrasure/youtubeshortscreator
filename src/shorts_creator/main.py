import logging
from pathlib import Path
from typing import Optional

from tqdm import tqdm
from shorts_creator.pipeline import (
    audio_retriever,
    speech_to_text,
    shorts_generator,
    storage,
    video_cutter,
)
from shorts_creator.domain.models import YouTubeShortsRecommendation
from shorts_creator.video_effect import video_effect_service
from shorts_creator.video_effect.strategies import VideoEffectsStrategy
from shorts_creator.settings.settings import parse_args, AppSettings
from shorts_creator.youtube.youtube import YouTubeService


log = logging.getLogger(__name__)


def process_shorts_with_progress(
    recommendation: YouTubeShortsRecommendation,
    settings: AppSettings,
    videos_output_dir: Path,
    youtube_service: Optional[YouTubeService] = None,
):
    num_strategies = 2 if settings.video_effect_strategy == VideoEffectsStrategy.BOTH else 1
    with tqdm(
        total=len(recommendation.shorts) * num_strategies,
        desc="Processing shorts",
        unit="short",
        dynamic_ncols=True,
    ) as pbar:
        for i, short in enumerate(recommendation.shorts):
            pbar.set_description(f"Processing short {i+1}/{len(recommendation.shorts)}")

            if settings.video_effect_strategy == VideoEffectsStrategy.BOTH:
                strategies = [VideoEffectsStrategy.BASIC, VideoEffectsStrategy.CROP]
                use_suffix = True
            else:
                strategies = [settings.video_effect_strategy]
                use_suffix = False

            for strategy in strategies:
                suffix = f"_{strategy.value}" if use_suffix else ""
                
                # Check if final output video already exists and refresh is disabled
                expected_filename = f"short_{i + 1}_{short.start_time:.0f}s-{short.end_time:.0f}s{suffix}.mp4"
                expected_path = videos_output_dir / expected_filename
                if expected_path.exists() and not settings.refresh:
                    log.info(f"Short video already exists, skipping strategy {strategy.value} for short {i+1}: {expected_path}")
                    pbar.update(1)
                    continue
                
                video_path = video_cutter.create_short_video(
                    input_video=settings.video_path,
                    short=short,
                    output_dir=videos_output_dir,
                    short_index=i,
                    debug=settings.debug,
                    refresh=settings.refresh,
                    remove_silence=False,
                    remove_silence_padding=settings.remove_silence_padding,
                    suffix=suffix,
                )
                pbar.set_postfix(
                    step=f"Video cut ({strategy.value})",
                    title=(
                        short.title[:20] + "..." if len(short.title) > 20 else short.title
                    ),
                )

                final_path = video_effect_service.apply_effects(
                    short=short,
                    settings=settings,
                    video_path=video_path,
                    strategy=strategy,
                    output_dir=videos_output_dir,
                    short_index=i,
                )
                pbar.set_postfix(
                    step=f"Effects applied ({strategy.value})",
                    title=(
                        short.title[:20] + "..." if len(short.title) > 20 else short.title
                    ),
                )
                video_path.unlink(missing_ok=True)
                final_path.rename(video_path)

                # Upload to YouTube if enabled
                if youtube_service:
                    pbar.set_postfix(
                        step=f"Uploading ({strategy.value})",
                        title=(
                            short.title[:20] + "..."
                            if len(short.title) > 20
                            else short.title
                        ),
                    )

                    youtube_service.upload_video(
                        video_path=video_path,
                        title=f"{short.title} ({strategy.value.capitalize()})",
                        description=short.description,
                        tags=short.tags,
                        privacy=settings.youtube_privacy,
                    )

                pbar.update(1)
                pbar.set_postfix(
                    step=f"Complete ({strategy.value})",
                    title=(
                        short.title[:20] + "..." if len(short.title) > 20 else short.title
                    ),
                )


def main():
    settings = parse_args()
    logging.basicConfig(level=logging.DEBUG if settings.debug else logging.INFO)

    log.info(
        f"Starting shorts creation: refresh={settings.refresh}, video = {settings.video_path}"
    )

    settings.data_dir.mkdir(parents=True, exist_ok=True)

    youtube_service = None
    if settings.youtube_upload:
        if not settings.youtube_client_id or not settings.youtube_client_secret:
            raise RuntimeError(
                "YouTube client ID and secret must be provided for uploading."
            )

        youtube_service = YouTubeService(
            client_id=settings.youtube_client_id,
            client_secret=settings.youtube_client_secret,
            project_id=settings.youtube_project_id,
            data_dir=settings.data_dir,
        )

        if not youtube_service.check_quota_status():
            raise RuntimeError("YouTube API quota exceeded or not available.")

    audio_file = audio_retriever.retrieve_audio(
        settings.video_path,
        settings.data_dir / "extracted_audio.mp3",
        refresh=settings.refresh,
        duration_seconds=settings.duration_seconds,
        debug=settings.debug,
    )

    log.info(f"Audio extracted to {audio_file}")
    speech = speech_to_text.convert_speech_to_text(
        audio_file, settings.data_dir / "speech.json", settings=settings
    )

    shorts = shorts_generator.generate_youtube_shorts_recommendations(
        speech, settings, settings.data_dir / "shorts.json"
    )

    process_shorts_with_progress(shorts, settings, settings.data_dir, youtube_service)

    if not settings.debug:
        audio_file.unlink(missing_ok=True)
    log.info("Shorts creation completed!")


if __name__ == "__main__":
    main()
