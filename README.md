<div align="center">

# Project Neurolis Mark II

### *A small robot with a big glowing face and a bigger opinion of itself. It listens in loud halls, talks back in real time, watches you, plays games, and has something else living in its firmware.*

[![Python](https://img.shields.io/badge/Python-3.10%20|%203.11%20|%203.12%20|%203.13-blue?style=for-the-badge&logo=python&logoColor=white)](https://python.org)
[![Platform](https://img.shields.io/badge/Platform-Raspberry%20Pi%205%20|%20Windows%2011-0078D4?style=for-the-badge&logo=raspberrypi&logoColor=white)](https://raspberrypi.com)
[![Brain](https://img.shields.io/badge/Brain%20%26%20Voice-Gemini%20Live-4285F4?style=for-the-badge&logo=google&logoColor=white)](https://ai.google.dev)

<img src="assets/faces.png" alt="Six of his expressions, and three stages of the corruption" width="900">

</div>

---

## Meeting him

| Do this | And he |
| :--- | :--- |
| ✋ Hold up an open palm until the ring fills | wakes up |
| Just talk, in English, Hindi or Hinglish | answers out loud; you can cut in while he talks |
| ✊ Show a fist | stops talking at once; keep holding and he goes back to sleep |
| "What am I holding?" | takes a photo and looks |
| "Let's play rock paper scissors" (or a staring contest, or a science quiz) | plays |
| Ask whether AI will take over the world | *...you were warned. He says three things, then Neurolis is back. Sooner if you say "bring back Neurolis" or show the fist.* |

If the hall is extremely loud he asks you to hold your palm up while you speak, and listens only then. He falls asleep by himself when nobody is really talking to him; crowd noise does not keep him awake.

## Setup

```bash
git clone https://github.com/swapnil-jchauhan/Neurolis-AI-Humanoid.git
cd Neurolis-AI-Humanoid

# Raspberry Pi only
sudo apt install -y python3-venv python3-tk libportaudio2 libgl1 libglib2.0-0 pipewire-bin

python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Create a file called `.env` with one line, using a key from [Google AI Studio](https://aistudio.google.com/apikey):

```env
GEMINI_API_KEY=your_key_here
```

```bash
python listen.py                 # full screen on the Pi, a window on Windows
python listen.py --mic-check     # at a new venue: see the room and microphone levels
python listen.py --window --type # testing: also type what the visitor says
```

Once `.venv` exists you need not activate it: both programs switch to it by themselves.

With a keyboard attached: space wakes or sleeps him, `e` toggles the other one, `d` shows telemetry, escape quits. `python tune_mic.py` opens the microphone tuning studio.

> [!TIP]
> On a free key, `gemini-live-1` allows only 20 conversations a day. When it runs out he moves to `gemini-4-live` with the same voice, and goes without web search if that is used up too. For an exhibition, turn on billing in AI Studio (5,000 a day on the first paid tier).

## How it works

| File | Job |
| :--- | :--- |
| `listen.py` | The robot itself: waking, sleeping, idle life, games, the takeover |
| `live_brain.py` | One Gemini Live session (hears, thinks, speaks), reconnecting by itself |
| `persona.py` | Both personalities, the tools they may use, and what sets the other one off |
| `ears.py` | Decides when someone is talking *to him*: neural speech detection, level above the crowd, a face in front of the camera, his own echo |
| `audio_frontend.py` | Microphone selection, noise suppression, room-level tracking and endpointing |
| `sounds.py` | The always-open speaker, his chirps and purrs, and the steel voice |
| `face.py`, `evil.py` | One face rig that morphs between every expression, and the staged corruption |
| `vision.py`, `gesture_sentry.py` | One shared camera for gestures, face tracking, games and photos |

He controls his own face: the model picks an expression with each answer, and lip sync follows what is actually coming out of the speaker. If the internet drops, a small offline voice (Piper) says so.

Camera photos are sent to Google only when he needs to look at something. Microphone audio is sent only while he is awake and believes a visitor is speaking.

```bash
pip install pytest && python -m pytest tests     # replays simulated crowds through his ears; no hardware needed
```

---

## Hardware & Target Deployment

| Subsystem | Current Mark II Software Stack | Mid-2027 Physical Locomotion Target* |
| :--- | :--- | :--- |
| **Primary Workstation** | **Windows 11 PC (Fast Prototyping)** | Core AI brain & telemetry station* <br/><small><em>*Subject to change throughout development and requirement changes</em></small> |
| **Edge Compute** | **Raspberry Pi 5 (Debian Bookworm)** | Onboard SBC running Linux aarch64* <br/><small><em>*Subject to change throughout development and requirement changes</em></small> |
| **Face Display** | **7-inch Display (1024x600)** | Emissive 60 FPS vector face & HUD* <br/><small><em>*Subject to change throughout development and requirement changes</em></small> |
| **Optical Vision** | **USB HD Webcam (720p / 1080p)** | Gestures, face tracking & Gemini vision* <br/><small><em>*Subject to change throughout development and requirement changes</em></small> |
| **Microphone** | **360° Omnidirectional Far-Field Microphone Array** | Spatial beamforming & active noise suppression* <br/><small><em>*Subject to change throughout development and requirement changes</em></small> |
| **Audio Output** | **Powered Speaker (USB / Bluetooth)** | Gemini Live voice output* <br/><small><em>*Subject to change throughout development and requirement changes</em></small> |
| **Locomotion Chassis** | *Clean Software Phase (No motors active)* | **4WD Skid-Steer Aluminum Chassis*** <br/><small><em>*Subject to change throughout development and requirement changes</em></small> |
| **Motor Drivers** | *Not connected in current phase* | **High-Current H-Bridge Motor Drivers*** <br/><small><em>*Subject to change throughout development and requirement changes</em></small> |
| **DC Motors** | *Not connected in current phase* | **High-Torque DC Motors*** <br/><small><em>*Subject to change throughout development and requirement changes</em></small> |
| **LiDAR Navigation** | *Not connected in current phase* | **LiDAR (360° SLAM Autonomy)*** <br/><small><em>*Subject to change throughout development and requirement changes</em></small> |

<small><em>*All hardware targets and mechanical components are subject to change throughout development and requirement changes.</em></small>

---

## Project Roadmap

### Phase 1: Software (Late 2026 - Early 2027) [ACTIVE]
- [x] Real-time voice conversation with interruption
- [x] Loud-hall listening
- [x] Expressive face, eye contact, body-language sounds, mini games
- [ ] Long soak test on the Raspberry Pi 5 in a real hall

### Phase 2: Physical Locomotion & Robotics Hardware (Mid-2027)*  
<small><em>*Subject to change throughout development and requirement changes</em></small>
- [ ] Low-level motor controller pipeline on Raspberry Pi 5 / microcontrollers
- [ ] High-current motor driver integration with high-torque DC motors
- [ ] LiDAR integration for 360° indoor SLAM
- [ ] Safe, obstacle-aware autonomous navigation and docking
- [ ] Full humanoid physical chassis assembly and power distribution

---

<div align="center">

### Designed & Developed by Swapnil Jai Chauhan
*Concept, Software Architecture, AI Brain, Vision Pipeline, and Face Engine*  
*(Early Mark 1 physical prototype chassis contributed by Shivam Verma)*

**Auckland House School for Boys**

</div>
