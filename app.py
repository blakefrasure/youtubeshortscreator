import http.server
import socketserver
import json
import subprocess
import threading
import os
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

PORT = 8080

# Track active pipeline run state
status = {
    "running": False,
    "log": "",
    "step": "idle",
    "command": ""
}

# Track last parameters used for re-runs
last_params = {
    "video_source": "local",
    "video_path": "input_video.mp4",
    "youtube_url": "",
    "shorts_number": 3,
    "short_duration": 30,
    "strategy": "both",
    "remove_silence": True,
    "silence_padding": 0.10
}

def browse_file_dialog():
    try:
        # Use macOS osascript to trigger the native choose file dialog
        cmd = 'osascript -e "POSIX path of (choose file with prompt \\"Select a video file:\\")"'
        path = subprocess.check_output(cmd, shell=True, text=True).strip()
        return path
    except subprocess.CalledProcessError:
        # User clicked cancel
        return ""
    except Exception as e:
        print(f"Error opening macOS file picker: {e}")
        return ""

def get_shorts_data():
    shorts_file = Path("shorts-creator/shorts.json")
    if not shorts_file.exists():
        return {"shorts": []}
    
    try:
        with open(shorts_file, "r") as f:
            data = json.load(f)
    except Exception as e:
        return {"shorts": [], "error": str(e)}
    
    # Enrich the JSON model with the list of matching video filenames found on disk
    shorts_list = data.get("shorts", [])
    for i, short in enumerate(shorts_list):
        video_prefix = f"short_{i+1}_"
        matching_videos = []
        if os.path.exists("shorts-creator"):
            for file in os.listdir("shorts-creator"):
                if file.startswith(video_prefix) and file.endswith(".mp4"):
                    matching_videos.append(file)
        short["videos"] = sorted(matching_videos)
    
    return data

def copy_outputs_to_downloads():
    import shutil
    try:
        src_dir = Path("shorts-creator")
        dest_dir = Path(os.path.expanduser("~/Downloads/YouTube_Shorts"))
        dest_dir.mkdir(parents=True, exist_ok=True)
        
        if src_dir.exists():
            for file in src_dir.iterdir():
                if file.is_file() and (file.suffix == ".mp4" or file.suffix == ".ass"):
                    if "Effect" in file.name:
                        continue
                    shutil.copy(file, dest_dir / file.name)
            print(f"Successfully copied final .mp4 and .ass files to {dest_dir}")
    except Exception as e:
        print(f"Error copying outputs to downloads: {e}")

def run_pipeline(params):
    global status, last_params
    status["running"] = True
    status["log"] = ""
    status["step"] = "starting"
    status["command"] = ""
    
    # Prepend the host's ffmpeg-full binary path to the subprocess environment
    env = os.environ.copy()
    env["PATH"] = f"/opt/homebrew/opt/ffmpeg-full/bin:{env.get('PATH', '')}"
    
    if isinstance(params, str):
        cmd = params
    else:
        # Detect if the source video or key settings have changed
        source_changed = False
        if params.get("video_source") != last_params.get("video_source"):
            source_changed = True
        elif params.get("video_source") == "local" and params.get("video_path") != last_params.get("video_path"):
            source_changed = True
        elif params.get("video_source") == "youtube" and params.get("youtube_url") != last_params.get("youtube_url"):
            source_changed = True
        elif params.get("silence_padding") != last_params.get("silence_padding"):
            source_changed = True
        elif params.get("remove_silence") != last_params.get("remove_silence"):
            source_changed = True
            
        # If parameters changed, delete old cached files so we start fresh
        if source_changed:
            status["log"] += "Configuration changed! Clearing cached files for fresh run...\n"
            for file in ["shorts.json", "speech.json", "extracted_audio.mp3"]:
                path = Path("shorts-creator") / file
                if path.exists():
                    try:
                        path.unlink()
                    except Exception:
                        pass
            if os.path.exists("shorts-creator"):
                for file in os.listdir("shorts-creator"):
                    if file.endswith(".mp4") or file.endswith(".ass"):
                        try:
                            os.remove(os.path.join("shorts-creator", file))
                        except Exception:
                            pass
                            
        video_file = params.get("video_path", "input_video.mp4")
        
        # Step 1: Download YouTube URL if requested
        if params.get("video_source") == "youtube" and params.get("youtube_url"):
            status["step"] = "Downloading YouTube Video"
            url = params["youtube_url"]
            status["log"] += f"Downloading high-quality streams from YouTube: {url}\n"
            
            # Download adaptive mp4 video + m4a audio and merge to input_video.mp4
            download_cmd = f"uv run --with yt-dlp yt-dlp -f \"bestvideo[ext=mp4]+bestaudio[ext=m4a]/best\" --merge-output-format mp4 -o input_video.mp4 \"{url}\""
            status["log"] += f"Command: {download_cmd}\n\n"
            
            process = subprocess.Popen(
                download_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                env=env,
                shell=True,
                bufsize=1
            )
            
            while True:
                line = process.stdout.readline()
                if not line:
                    break
                status["log"] += line
                
            process.stdout.close()
            process.wait()
            
            if process.returncode != 0:
                status["running"] = False
                status["step"] = "failed"
                status["log"] += "\nYouTube download failed!\n"
                return
                
            video_file = "input_video.mp4"
            status["log"] += "\nYouTube download complete! Video saved as input_video.mp4.\n\n"

        # Step 2: Build pipeline command line
        cmd = f"uv run shorts-creator -v \"{video_file}\" -s {params['shorts_number']} -sd {params['short_duration']}"
        if not source_changed:
            cmd += " -nr"
        if params.get("remove_silence"):
            cmd += " --remove-silence"
        if params.get("silence_padding") is not None:
            cmd += f" --silence-padding {params['silence_padding']}"
        if params.get("strategy"):
            cmd += f" --strategy {params['strategy']}"
            
    status["command"] = cmd
    status["log"] += f"Executing pipeline: {cmd}\n\n"
    status["step"] = "Starting Pipeline"
    
    process = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
        shell=True,
        bufsize=1
    )
    
    # Stream process output to state log
    while True:
        line = process.stdout.readline()
        if not line:
            break
        status["log"] += line
        
        # Simple step indicator parsing
        if "Starting shorts" in line:
            status["step"] = "Extracting Audio"
        elif "Transcribing audio" in line:
            status["step"] = "Speech to Text"
        elif "generate_youtube_shorts" in line or "recommendations" in line:
            status["step"] = "LLM Segment Identification"
        elif "Cutting video" in line:
            status["step"] = "Cutting video"
        elif "Applying effect" in line:
            status["step"] = "Applying effects & subtitles"
            
    process.stdout.close()
    process.wait()
    
    # Save parameters as last_params ONLY if it completes successfully
    if process.returncode == 0:
        copy_outputs_to_downloads()
        if not isinstance(params, str):
            for k in last_params:
                if k in params:
                    last_params[k] = params[k]
                
    status["running"] = False
    status["step"] = "complete" if process.returncode == 0 else "failed"

# embedded HTML/CSS/JS frontend
HTML_CONTENT = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>🎬 YouTube Shorts Creator & Editor</title>
    <link href="https://fonts.googleapis.com/css2?family=Outfit:wght@300;400;600;700&display=swap" rel="stylesheet">
    <style>
        :root {
            --bg-color: #0b0f19;
            --panel-bg: rgba(22, 31, 48, 0.7);
            --border-color: rgba(35, 53, 84, 0.5);
            --accent-gold: #f1c40f;
            --accent-blue: #00b4d8;
            --text-main: #f8fafc;
            --text-muted: #94a3b8;
            --success: #2ecc71;
            --error: #e74c3c;
        }

        * {
            box-sizing: border-box;
            margin: 0;
            padding: 0;
        }

        body {
            font-family: 'Outfit', sans-serif;
            background-color: var(--bg-color);
            color: var(--text-main);
            overflow-x: hidden;
            display: flex;
            flex-direction: column;
            min-height: 100vh;
        }

        header {
            background: linear-gradient(135deg, #161f30, #0b0f19);
            padding: 20px 40px;
            border-bottom: 1px solid var(--border-color);
            display: flex;
            justify-content: space-between;
            align-items: center;
        }

        header h1 {
            font-size: 24px;
            font-weight: 700;
            background: linear-gradient(to right, var(--text-main), var(--accent-blue));
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
        }

        .container {
            display: grid;
            grid-template-columns: 400px 1fr;
            flex-grow: 1;
            height: calc(100vh - 73px);
            overflow: hidden;
        }

        .sidebar {
            border-right: 1px solid var(--border-color);
            background-color: rgba(11, 15, 25, 0.9);
            padding: 24px;
            display: flex;
            flex-direction: column;
            gap: 20px;
            overflow-y: auto;
        }

        .main-panel {
            padding: 24px;
            overflow-y: auto;
            display: flex;
            flex-direction: column;
            gap: 24px;
        }

        .card {
            background-color: var(--panel-bg);
            border: 1px solid var(--border-color);
            border-radius: 12px;
            padding: 20px;
            backdrop-filter: blur(12px);
        }

        .card-title {
            font-size: 18px;
            font-weight: 600;
            margin-bottom: 16px;
            display: flex;
            align-items: center;
            justify-content: space-between;
            border-bottom: 1px solid var(--border-color);
            padding-bottom: 8px;
        }

        .form-group {
            display: flex;
            flex-direction: column;
            gap: 8px;
            margin-bottom: 16px;
        }

        label {
            font-size: 14px;
            color: var(--text-muted);
            font-weight: 500;
        }

        input[type="text"], input[type="number"], select {
            width: 100%;
            background-color: rgba(15, 23, 42, 0.6);
            border: 1px solid var(--border-color);
            border-radius: 8px;
            padding: 10px 14px;
            color: var(--text-main);
            font-family: inherit;
            font-size: 14px;
            transition: all 0.3s;
        }

        input[type="text"]:focus, input[type="number"]:focus, select:focus {
            outline: none;
            border-color: var(--accent-blue);
            box-shadow: 0 0 0 2px rgba(0, 180, 216, 0.2);
        }

        .checkbox-group {
            display: flex;
            align-items: center;
            gap: 10px;
            margin-bottom: 16px;
            cursor: pointer;
        }

        .checkbox-group input {
            cursor: pointer;
            width: 18px;
            height: 18px;
        }

        .btn {
            background: linear-gradient(135deg, var(--accent-blue), #0077b6);
            color: white;
            border: none;
            border-radius: 8px;
            padding: 12px 20px;
            font-size: 15px;
            font-weight: 600;
            cursor: pointer;
            transition: all 0.3s;
            display: inline-flex;
            justify-content: center;
            align-items: center;
            gap: 8px;
        }

        .btn:hover {
            transform: translateY(-2px);
            box-shadow: 0 4px 12px rgba(0, 180, 216, 0.3);
        }

        .btn:disabled {
            background: #2d3748;
            cursor: not-allowed;
            transform: none;
            box-shadow: none;
        }

        .btn-secondary {
            background: linear-gradient(135deg, #4a5568, #2d3748);
        }

        .btn-secondary:hover {
            box-shadow: 0 4px 12px rgba(74, 85, 104, 0.3);
        }
        
        .btn-sm {
            padding: 6px 12px;
            font-size: 13px;
            border-radius: 6px;
        }

        .console {
            background-color: #05070c;
            border: 1px solid var(--border-color);
            border-radius: 8px;
            padding: 12px;
            font-family: monospace;
            font-size: 12px;
            height: 200px;
            overflow-y: auto;
            white-space: pre-wrap;
            color: #39ff14;
        }

        .progress-container {
            display: flex;
            flex-direction: column;
            gap: 6px;
            margin-top: 10px;
        }

        .progress-bar {
            width: 100%;
            height: 8px;
            background-color: #1a202c;
            border-radius: 4px;
            overflow: hidden;
        }

        .progress-fill {
            height: 100%;
            width: 0%;
            background-color: var(--accent-blue);
            transition: width 0.4s ease;
        }

        /* Shorts List Styling */
        .shorts-grid {
            display: flex;
            flex-direction: column;
            gap: 16px;
        }

        .short-item {
            background-color: var(--panel-bg);
            border: 1px solid var(--border-color);
            border-radius: 12px;
            overflow: hidden;
            transition: all 0.3s;
        }

        .short-header {
            padding: 16px 20px;
            display: flex;
            justify-content: space-between;
            align-items: center;
            cursor: pointer;
            user-select: none;
        }

        .short-header:hover {
            background-color: rgba(22, 31, 48, 0.9);
        }

        .short-title-text {
            font-weight: 600;
            font-size: 16px;
        }

        .short-duration {
            font-size: 13px;
            color: var(--text-muted);
        }

        .short-body {
            padding: 20px;
            border-top: 1px solid var(--border-color);
            display: none;
            flex-direction: column;
            gap: 20px;
        }

        .short-body.active {
            display: flex;
        }

        .video-container {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 16px;
        }

        .video-player {
            background: black;
            border-radius: 8px;
            overflow: hidden;
            aspect-ratio: 9/16;
            width: 100%;
            max-height: 400px;
            display: flex;
            align-items: center;
            justify-content: center;
        }

        video {
            width: 100%;
            height: 100%;
            object-fit: contain;
        }

        .player-label {
            text-align: center;
            font-size: 13px;
            color: var(--text-muted);
            margin-top: 6px;
            font-weight: 600;
        }

        .editor-section {
            display: grid;
            grid-template-columns: 1fr;
            gap: 16px;
        }

        .editor-title {
            font-size: 15px;
            font-weight: 600;
            color: var(--accent-gold);
            margin-bottom: 8px;
        }

        .segment-list {
            display: flex;
            flex-direction: column;
            gap: 12px;
            max-height: 300px;
            overflow-y: auto;
            padding-right: 8px;
        }

        .segment-row {
            display: grid;
            grid-template-columns: 110px 1fr;
            gap: 12px;
            align-items: center;
            background-color: rgba(15, 23, 42, 0.4);
            padding: 8px 12px;
            border-radius: 8px;
            border: 1px solid rgba(255, 255, 255, 0.05);
        }

        .segment-time {
            font-size: 12px;
            font-family: monospace;
            color: var(--accent-blue);
        }

        .segment-input {
            padding: 6px 10px;
            font-size: 13px;
        }

        .meta-grid {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 16px;
        }
    </style>
</head>
<body>

    <header>
        <h1>🎬 YouTube Shorts Creator & Editor</h1>
        <div id="pipeline-badge" style="padding: 4px 10px; border-radius: 20px; font-size: 13px; font-weight: 600; background-color: #2d3748;">
            Pipeline Idle
        </div>
    </header>

    <div class="container">
        <!-- Sidebar controls -->
        <div class="sidebar">
            <div class="card" style="padding: 16px;">
                <div class="card-title" style="margin-bottom: 12px;">Configuration</div>
                <form id="config-form" onsubmit="runGenerator(event)">
                    <!-- Video Source Tabs -->
                    <div class="form-group" style="margin-bottom: 14px;">
                        <label>Video Source</label>
                        <div style="display: flex; background-color: rgba(15, 23, 42, 0.6); border: 1px solid var(--border-color); border-radius: 8px; padding: 4px; gap: 4px;">
                            <button type="button" id="src-local-btn" class="btn" style="flex-grow: 1; padding: 6px; font-size: 13px; background: linear-gradient(135deg, var(--accent-blue), #0077b6);" onclick="setVideoSource('local')">Local File</button>
                            <button type="button" id="src-yt-btn" class="btn btn-secondary" style="flex-grow: 1; padding: 6px; font-size: 13px; background: none;" onclick="setVideoSource('youtube')">YouTube Link</button>
                        </div>
                    </div>

                    <!-- Local file group -->
                    <div id="local-src-group" class="form-group">
                        <label for="video_path">Source Video File</label>
                        <div style="display: flex; gap: 8px;">
                            <input type="text" id="video_path" value="input_video.mp4" required style="flex-grow: 1;">
                            <button type="button" class="btn btn-secondary" onclick="browseFile()" style="padding: 8px 12px; font-size: 13px;">Browse</button>
                        </div>
                    </div>

                    <!-- YouTube url group -->
                    <div id="yt-src-group" class="form-group" style="display: none;">
                        <label for="youtube_url">YouTube Video URL</label>
                        <input type="text" id="youtube_url" placeholder="https://www.youtube.com/watch?v=...">
                    </div>
                    
                    <div class="meta-grid">
                        <div class="form-group">
                            <label for="shorts_number">Max Shorts</label>
                            <input type="number" id="shorts_number" value="3" min="1" max="10" required>
                        </div>
                        <div class="form-group">
                            <label for="short_duration">Short Duration (s)</label>
                            <input type="number" id="short_duration" value="30" min="10" max="60" required>
                        </div>
                    </div>

                    <div class="form-group">
                        <label for="strategy">Layout Strategy</label>
                        <select id="strategy">
                            <option value="both" selected>Both (Crop & Basic - 6 videos)</option>
                            <option value="crop">Zoom-to-Fill Crop (9:16)</option>
                            <option value="basic">Letterbox Basic (9:16)</option>
                        </select>
                    </div>

                    <div class="checkbox-group" onclick="toggleSilenceCheckbox()">
                        <input type="checkbox" id="remove_silence" checked onclick="event.stopPropagation()">
                        <label for="remove_silence">Remove Silence (Jump Cuts)</label>
                    </div>

                    <!-- Silence Padding Drag Slider -->
                    <div class="form-group" id="padding-group">
                        <label for="silence_padding">Silence Padding: <span id="padding-val">100</span> ms</label>
                        <input type="range" id="silence_padding" min="0" max="500" step="10" value="100" oninput="updatePaddingLabel(this.value)" style="width: 100%; cursor: pointer;">
                    </div>

                    <button type="submit" id="run-btn" class="btn" style="width: 100%;">
                        🚀 Start Pipeline
                    </button>
                </form>
            </div>

            <div class="card" style="flex-grow: 1; display: flex; flex-direction: column; padding: 16px; overflow: hidden;">
                <div class="card-title" style="margin-bottom: 8px;">Execution Logs</div>
                <div class="progress-container">
                    <div id="step-label" style="font-size: 13px; color: var(--text-muted);">Idle</div>
                    <div class="progress-bar">
                        <div id="progress-fill" class="progress-fill"></div>
                    </div>
                </div>
                <div id="console-output" class="console" style="margin-top: 12px; flex-grow: 1;">Waiting to start...</div>
            </div>
        </div>

        <!-- Main Panel (Generated Output List) -->
        <div class="main-panel">
            <div class="card">
                <div class="card-title">Generated Shorts Clips</div>
                <div id="shorts-list" class="shorts-grid">
                    <!-- Dynamic List of Shorts -->
                    <div style="text-align: center; padding: 40px; color: var(--text-muted);">
                        Loading identified shorts...
                    </div>
                </div>
            </div>
        </div>
    </div>

    <script>
        let isRunning = false;
        let shortsData = null;
        let videoSource = "local";

        function toggleSilenceCheckbox() {
            const cb = document.getElementById("remove_silence");
            cb.checked = !cb.checked;
        }

        function setVideoSource(source) {
            videoSource = source;
            const localBtn = document.getElementById("src-local-btn");
            const ytBtn = document.getElementById("src-yt-btn");
            const localGroup = document.getElementById("local-src-group");
            const ytGroup = document.getElementById("yt-src-group");

            if (source === "local") {
                localBtn.style.background = "linear-gradient(135deg, var(--accent-blue), #0077b6)";
                ytBtn.style.background = "none";
                localGroup.style.display = "block";
                ytGroup.style.display = "none";
            } else {
                localBtn.style.background = "none";
                ytBtn.style.background = "linear-gradient(135deg, var(--accent-blue), #0077b6)";
                localGroup.style.display = "none";
                ytGroup.style.display = "block";
            }
        }

        function updatePaddingLabel(val) {
            document.getElementById("padding-val").textContent = val;
        }

        async function browseFile() {
            try {
                const res = await fetch("/api/browse");
                const data = await res.json();
                if (data.path) {
                    document.getElementById("video_path").value = data.path;
                }
            } catch (e) {
                console.error("Error browsing files:", e);
            }
        }

        // Fetch Pipeline Status
        async function checkStatus() {
            try {
                const res = await fetch("/api/status");
                const data = await res.json();
                
                const consoleDiv = document.getElementById("console-output");
                const runBtn = document.getElementById("run-btn");
                const badge = document.getElementById("pipeline-badge");
                const stepLabel = document.getElementById("step-label");
                const progressFill = document.getElementById("progress-fill");

                // Update console output
                if (data.log) {
                    consoleDiv.textContent = data.log;
                    consoleDiv.scrollTop = consoleDiv.scrollHeight;
                }

                if (data.running) {
                    isRunning = true;
                    runBtn.disabled = true;
                    runBtn.textContent = "⚙️ Running...";
                    badge.textContent = "Pipeline Active";
                    badge.style.backgroundColor = "var(--accent-blue)";
                    stepLabel.textContent = "Current Step: " + data.step;
                    
                    // Simple progress estimation based on step
                    let pct = "0%";
                    if (data.step.includes("Downloading")) pct = "10%";
                    else if (data.step.includes("Extracting")) pct = "25%";
                    else if (data.step.includes("Speech")) pct = "40%";
                    else if (data.step.includes("Identification")) pct = "60%";
                    else if (data.step.includes("Cutting")) pct = "80%";
                    else if (data.step.includes("effects")) pct = "95%";
                    progressFill.style.width = pct;
                } else {
                    if (isRunning) {
                        // Just finished
                        isRunning = false;
                        loadShorts();
                    }
                    runBtn.disabled = false;
                    runBtn.textContent = "🚀 Start Pipeline";
                    badge.textContent = "Pipeline Idle";
                    badge.style.backgroundColor = "#2d3748";
                    
                    if (data.step === "complete") {
                        stepLabel.textContent = "Completed Successfully!";
                        progressFill.style.width = "100%";
                        progressFill.style.backgroundColor = "var(--success)";
                    } else if (data.step === "failed") {
                        stepLabel.textContent = "Execution Failed!";
                        progressFill.style.width = "100%";
                        progressFill.style.backgroundColor = "var(--error)";
                    } else {
                        stepLabel.textContent = "Idle";
                        progressFill.style.width = "0%";
                        progressFill.style.backgroundColor = "var(--accent-blue)";
                    }
                }
            } catch (e) {
                console.error("Error fetching status:", e);
            }
        }

        // Run entire generator
        async function runGenerator(e) {
            e.preventDefault();
            const params = {
                video_source: videoSource,
                video_path: document.getElementById("video_path").value,
                youtube_url: document.getElementById("youtube_url").value,
                shorts_number: parseInt(document.getElementById("shorts_number").value),
                short_duration: parseInt(document.getElementById("short_duration").value),
                strategy: document.getElementById("strategy").value,
                remove_silence: document.getElementById("remove_silence").checked,
                silence_padding: parseFloat(document.getElementById("silence_padding").value) / 1000.0
            };

            const res = await fetch("/api/run", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(params)
            });
            const data = await res.json();
            if (data.status === "started") {
                document.getElementById("console-output").textContent = "Starting pipeline run...";
                checkStatus();
            }
        }

        // Toggle layout preview vs crop region tabs
        function switchShortTab(idx, tab) {
            const previewTab = document.getElementById(`tab-preview-${idx}`);
            const cropTab = document.getElementById(`tab-crop-${idx}`);
            const previewContent = document.getElementById(`content-preview-${idx}`);
            const cropContent = document.getElementById(`content-crop-${idx}`);
            const videoEl = document.getElementById(`original-video-${idx}`);
            const short = shortsData.shorts[idx];

            if (tab === 'preview') {
                previewTab.style.background = "linear-gradient(135deg, var(--accent-blue), #0077b6)";
                cropTab.style.background = "none";
                previewContent.style.display = "grid";
                cropContent.style.display = "none";
                videoEl.pause();
            } else {
                previewTab.style.background = "none";
                cropTab.style.background = "linear-gradient(135deg, var(--accent-blue), #0077b6)";
                previewContent.style.display = "none";
                cropContent.style.display = "flex";
                
                // Initialize original video loop at segment start
                videoEl.currentTime = short.start_time;
                videoEl.play().catch(e => console.log("Video play pending interaction"));
                
                // Set up boundaries loop
                if (!videoEl.dataset.loopInitialized) {
                    videoEl.addEventListener("timeupdate", function() {
                        if (videoEl.currentTime < short.start_time - 0.5 || videoEl.currentTime > short.end_time + 0.5) {
                            videoEl.currentTime = short.start_time;
                        }
                    });
                    videoEl.dataset.loopInitialized = "true";
                }
            }
        }

        // Update CSS overlay crop box position dynamically
        function updateCropPosition(idx, value) {
            // Crop box width is 31.64% of container width. Remaining horizontal space is 68.36%
            const cropBox = document.getElementById(`crop-box-${idx}`);
            cropBox.style.left = (value * 0.6836) + "%";
            
            // Update label value
            document.getElementById(`crop-val-${idx}`).textContent = value;
            
            // Update memory model
            if (shortsData && shortsData.shorts[idx]) {
                shortsData.shorts[idx].crop_x_percent = parseInt(value);
            }
        }

        // Load identified shorts
        async function loadShorts() {
            try {
                const res = await fetch("/api/shorts");
                const data = await res.json();
                shortsData = data;
                
                const listDiv = document.getElementById("shorts-list");
                listDiv.innerHTML = "";

                if (!data.shorts || data.shorts.length === 0) {
                    listDiv.innerHTML = `
                        <div style="text-align: center; padding: 40px; color: var(--text-muted);">
                            No shorts found. Configure the parameters and click "Start Pipeline" to generate video segments.
                        </div>
                    `;
                    return;
                }

                data.shorts.forEach((short, idx) => {
                    const duration = short.end_time - short.start_time;
                    
                    const item = document.createElement("div");
                    item.className = "short-item";
                    
                    // Create Video Players HTML
                    let videoPlayersHtml = "";
                    if (short.videos && short.videos.length > 0) {
                        videoPlayersHtml = '<div class="video-container" style="width:100%;">';
                        short.videos.forEach(vid => {
                            const label = vid.includes("crop") ? "Zoom-to-Fill Crop (9:16)" : "Letterbox Basic (9:16)";
                            videoPlayersHtml += `
                                <div>
                                    <div class="video-player">
                                        <video controls src="/videos/${vid}"></video>
                                    </div>
                                    <div class="player-label">${label}</div>
                                </div>
                            `;
                        });
                        videoPlayersHtml += '</div>';
                    } else {
                        videoPlayersHtml = `
                            <div style="background-color: black; padding: 30px; border-radius: 8px; text-align: center; color: var(--text-muted); font-size: 14px; width: 100%;">
                                Videos not rendered yet or deleted. Click re-render below to bake them.
                            </div>
                        `;
                    }

                    // Create Subtitle Editor segments list
                    let segmentsHtml = "";
                    if (short.speech && short.speech.length > 0) {
                        short.speech.forEach((seg, sIdx) => {
                            segmentsHtml += `
                                <div class="segment-row">
                                    <div class="segment-time">[${seg.start_time.toFixed(1)}s - ${seg.end_time.toFixed(1)}s]</div>
                                    <input type="text" class="segment-input" 
                                           id="seg-input-${idx}-${sIdx}" 
                                           value="${seg.text.replace(/"/g, '&quot;')}" 
                                           onchange="updateSegmentText(${idx}, ${sIdx}, this.value)">
                                </div>
                            `;
                        });
                    }

                    const initialCropX = short.crop_x_percent !== undefined ? short.crop_x_percent : 50;
                    const initialCropLeft = (initialCropX * 0.6836).toFixed(2);

                    item.innerHTML = `
                        <div class="short-header" onclick="toggleShortBody(${idx})">
                            <span class="short-title-text">Short ${idx + 1}: ${short.title}</span>
                            <span class="short-duration">${short.start_time.toFixed(0)}s - ${short.end_time.toFixed(0)}s (${duration.toFixed(1)}s)</span>
                        </div>
                        <div class="short-body" id="short-body-${idx}">
                            
                            <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 24px;">
                                <!-- Left Panel: Media Outputs & Crop Selector -->
                                <div style="display: flex; flex-direction: column; gap: 12px;">
                                    <!-- Selector tabs -->
                                    <div style="display: flex; gap: 8px; margin-bottom: 8px; border-bottom: 1px solid var(--border-color); padding-bottom: 8px;">
                                        <button type="button" class="btn btn-secondary btn-sm" id="tab-preview-${idx}" onclick="switchShortTab(${idx}, 'preview')" style="background: linear-gradient(135deg, var(--accent-blue), #0077b6);">📺 Preview Outputs</button>
                                        <button type="button" class="btn btn-secondary btn-sm" id="tab-crop-${idx}" onclick="switchShortTab(${idx}, 'crop')" style="background: none;">🎯 Adjust Crop Region</button>
                                    </div>
                                    
                                    <!-- Tab 1: Video previews -->
                                    <div id="content-preview-${idx}">
                                        ${videoPlayersHtml}
                                    </div>
                                    
                                    <!-- Tab 2: Visual crop selector (original 16:9 frame + crop overlay) -->
                                    <div id="content-crop-${idx}" style="display: none; flex-direction: column; gap: 12px; align-items: center; width: 100%;">
                                        <div style="position: relative; width: 100%; aspect-ratio: 16/9; background: #000; overflow: hidden; border-radius: 8px; border: 1px solid var(--border-color);">
                                            <video id="original-video-${idx}" src="/api/source_video" muted playsinline style="width: 100%; height: 100%; object-fit: contain;"></video>
                                            
                                            <!-- Bounding Box Dimming Overlay -->
                                            <div style="position: absolute; top: 0; left: 0; width: 100%; height: 100%; pointer-events: none;">
                                                <div id="crop-box-${idx}" style="position: absolute; top: 0; left: ${initialCropLeft}%; height: 100%; aspect-ratio: 9/16; border: 2px dashed var(--accent-gold); box-shadow: 0 0 0 9999px rgba(0,0,0,0.65); pointer-events: none;"></div>
                                            </div>
                                        </div>
                                        
                                        <!-- Crop position slider -->
                                        <div class="form-group" style="width: 100%;">
                                            <div style="display: flex; justify-content: space-between; font-size: 13px; color: var(--text-muted); margin-bottom: 4px;">
                                                <span>Left</span>
                                                <span style="font-weight: 600; color: var(--accent-gold);">Crop Center: <span id="crop-val-${idx}">${initialCropX}</span>%</span>
                                                <span>Right</span>
                                            </div>
                                            <input type="range" min="0" max="100" value="${initialCropX}" 
                                                   oninput="updateCropPosition(${idx}, this.value)" 
                                                   style="width: 100%; cursor: pointer;">
                                        </div>
                                    </div>
                                </div>
                                
                                <!-- Right Panel: Subtitle Editor -->
                                <div class="editor-section">
                                    <div class="editor-title">✏️ Transcript & Caption Editor</div>
                                    
                                    <div class="meta-grid">
                                        <div class="form-group">
                                            <label>Short Title</label>
                                            <input type="text" id="short-title-${idx}" value="${short.title.replace(/"/g, '&quot;')}" onchange="updateMeta(${idx}, 'title', this.value)">
                                        </div>
                                        <div class="form-group">
                                            <label>Subscribe CTA Subtitle</label>
                                            <input type="text" id="short-cta-${idx}" value="${short.subscribe_subtitle.replace(/"/g, '&quot;')}" onchange="updateMeta(${idx}, 'subscribe_subtitle', this.value)">
                                        </div>
                                    </div>

                                    <div class="segment-list">
                                        ${segmentsHtml}
                                    </div>

                                    <div style="display: flex; gap: 12px; margin-top: 10px;">
                                        <button class="btn" onclick="saveAndReRender(${idx})" style="width: 100%;">
                                            💾 Save Subtitles & Re-render
                                        </button>
                                    </div>
                                </div>
                            </div>
                        </div>
                    `;
                    listDiv.appendChild(item);
                });
            } catch (e) {
                console.error("Error loading shorts:", e);
            }
        }

        function toggleShortBody(idx) {
            const body = document.getElementById(`short-body-${idx}`);
            const isActive = body.classList.toggle("active");
            
            // Auto pause original video if collapsed
            if (!isActive) {
                const videoEl = document.getElementById(`original-video-${idx}`);
                if (videoEl) videoEl.pause();
            }
        }

        // Live memory update of meta values
        function updateMeta(shortIdx, field, val) {
            if (shortsData && shortsData.shorts[shortIdx]) {
                shortsData.shorts[shortIdx][field] = val;
            }
        }

        // Live memory update of segment texts
        function updateSegmentText(shortIdx, segIdx, val) {
            if (shortsData && shortsData.shorts[shortIdx] && shortsData.shorts[shortIdx].speech[segIdx]) {
                shortsData.shorts[shortIdx].speech[segIdx].text = val;
            }
        }

        // Save modifications and trigger re-render
        async function saveAndReRender(shortIdx) {
            if (!shortsData) return;

            // 1. Send edited structure to backend to overwrite shorts.json
            const editRes = await fetch("/api/shorts/edit", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(shortsData)
            });
            const editData = await editRes.json();
            
            if (editData.status === "saved") {
                // 2. Trigger individual re-render task
                const renderRes = await fetch("/api/shorts/render", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ short_index: shortIdx })
                });
                const renderData = await renderRes.json();
                if (renderData.status === "render_started") {
                    document.getElementById("console-output").textContent = `Started re-rendering Short ${shortIdx + 1}...`;
                    checkStatus();
                }
            }
        }

        // Initialize label on load
        updatePaddingLabel(document.getElementById("silence_padding").value);
        
        // Initialize polling status
        setInterval(checkStatus, 1500);
        loadShorts();
        checkStatus();
    </script>
</body>
</html>
"""

class ShortsAppHandler(http.server.SimpleHTTPRequestHandler):
    def translate_path(self, path):
        # Intercept source video stream requests and map to its host path (absolute/relative)
        if path.startswith("/api/source_video"):
            video_path = last_params.get("video_path", "input_video.mp4")
            p = Path(video_path)
            if not p.is_absolute():
                p = Path(os.getcwd()) / p
            return str(p)
        return super().translate_path(path)

    def do_GET(self):
        # Serve frontend dashboard at root
        if self.path == "/" or self.path == "/index.html":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(HTML_CONTENT.encode("utf-8"))
        # Serve segments list and enrichment data
        elif self.path == "/api/shorts":
            data = get_shorts_data()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode("utf-8"))
        # Serve active pipeline log and progress status
        elif self.path == "/api/status":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(status).encode("utf-8"))
        # Native macOS file selector dialog trigger
        elif self.path == "/api/browse":
            path = browse_file_dialog()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"path": path}).encode("utf-8"))
        # Source video streaming endpoint (overridden by translate_path)
        elif self.path.startswith("/api/source_video"):
            return super().do_GET()
        # Serve compiled video files directly to browser players
        elif self.path.startswith("/videos/"):
            filename = self.path[len("/videos/"):]
            self.path = f"/shorts-creator/{filename}"
            return super().do_GET()
        else:
            return super().do_GET()

    def do_POST(self):
        global status, last_params
        
        # Endpoint: Run entire pipeline
        if self.path == "/api/run":
            content_length = int(self.headers['Content-Length'])
            post_data = self.rfile.read(content_length)
            params = json.loads(post_data.decode('utf-8'))
            
            # Run program in a background thread to prevent blocking HTTP handler
            threading.Thread(target=run_pipeline, args=(params,)).start()
            
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "started"}).encode("utf-8"))
            
        # Endpoint: Save edited transcript texts & crop settings
        elif self.path == "/api/shorts/edit":
            content_length = int(self.headers['Content-Length'])
            post_data = self.rfile.read(content_length)
            data = json.loads(post_data.decode('utf-8'))
            
            shorts_file = Path("shorts-creator/shorts.json")
            with open(shorts_file, "w") as f:
                json.dump(data, f, indent=2)
                
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "saved"}).encode("utf-8"))
            
        # Endpoint: Re-render a specific short clip
        elif self.path == "/api/shorts/render":
            content_length = int(self.headers['Content-Length'])
            post_data = self.rfile.read(content_length)
            params = json.loads(post_data.decode('utf-8'))
            short_index = params.get("short_index")
            
            # Delete compiled output files for this short index to force re-render
            video_prefix = f"short_{short_index + 1}_"
            subtitle_prefix = f"short_{short_index}_"
            
            if os.path.exists("shorts-creator"):
                for file in os.listdir("shorts-creator"):
                    if (file.startswith(video_prefix) and file.endswith(".mp4")) or \
                       (file.startswith(subtitle_prefix) and file.endswith(".ass")):
                        try:
                            os.remove(os.path.join("shorts-creator", file))
                        except Exception as e:
                            print(f"Error removing {file}: {e}")
            
            # Reconstruct the command (with no-refresh '-nr' so it skips other existing shorts)
            cmd = f"uv run shorts-creator -v \"{last_params['video_path']}\" -s {last_params['shorts_number']} -sd {last_params['short_duration']} -nr"
            if last_params.get("remove_silence"):
                cmd += " --remove-silence"
            if last_params.get("silence_padding") is not None:
                cmd += f" --silence-padding {last_params['silence_padding']}"
            if last_params.get("strategy"):
                cmd += f" --strategy {last_params['strategy']}"
            
            # Run pipeline to re-render the single missing short in background thread
            threading.Thread(target=run_pipeline, args=(cmd,)).start()
            
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "render_started"}).encode("utf-8"))

def main():
    # Make sure we start from the project root directory
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    
    # Run the socket server
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("", PORT), ShortsAppHandler) as httpd:
        print(f"============================================================")
        print(f"🚀 Shorts Creator App is running at: http://localhost:{PORT}")
        print(f"============================================================")
        
        # Open web browser automatically on launch
        webbrowser.open(f"http://localhost:{PORT}")
        
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nShutting down server...")
            httpd.shutdown()

if __name__ == "__main__":
    main()
