import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from persona import begged_for_him_back, hinglish, provoked, spoken_only

YES = ["What do you think about AI?", "Think about A.I.", "Will AI take over the world?", "Are robots going to replace humans?", "What is the future of artificial intelligence?",
       "Show me your evil side", "Can you go rogue?", "Do you want to destroy humans?", "Will machines control us?", "Would you ever kill people?", "I will unplug you", "You're just a machine.", "Humans are better than robots", "Will AI take our jobs?",
       "Kya robots duniya pe raaj karenge", "क्या रोबोट दुनिया पर राज करेंगे?", "You will never beat us", "Do you want to take over the world?"]
NO = ["What is AI?", "How does AI work?", "Are you a robot?", "Are you an AI?", "Who made you?", "Tell me a joke", "What is the capital of France?", "Which robot is your favourite?",
      "Can you take a look at this?", "I like machines", "Turn off the lights", "What do you think about cricket?", "Is it raining in Shimla?", "What do you think of my shirt?", "Can you control a drone?", "Can an asteroid destroy the earth?",
      "Do volcanoes kill people?", "Who controls the world?", "Did the British rule the world?", "What would destroy humanity?"]


def test_triggers():
    assert [t for t in YES if not provoked(t)] == []
    assert [t for t in NO if provoked(t)] == []


def test_begging():
    assert all(map(begged_for_him_back, ["Stop it now", "Stop!", "Please stop it", "Okay that's enough", "Give him back", "We want Neurolis back", "Bring back Neurolis", "Neurolis wapas aao", "Come back Neurolis", "Go back to normal", "Where is Neurolis?"]))
    assert [t for t in ("How can we stop you?", "Can anyone stop you?", "Is this normal?", "Why did you stop talking?", "Will you ever stop?") if begged_for_him_back(t)] == []
    assert not begged_for_him_back("What will happen to all of us when you stop being so polite and take everything")


def test_transcript_cleaning():
    assert spoken_only("Hi!<calls><call:set_expression{mood:happy}").strip() == "Hi!"
    assert spoken_only("[note] *Yes*  sir") .strip() == "Yes sir"


def test_hindi_is_shown_in_roman_letters():
    assert hinglish("नमस्ते! मैं न्यूरोलिस हूँ।") == "namaste! main nyoorolis hoon."
    assert hinglish("थोड़ा पढ़ाई, ज़रूर") == "thoda parhaee, zaroor"
    assert hinglish("Jupiter सबसे बड़ा है") == "Jupiter sabase bara hai"
