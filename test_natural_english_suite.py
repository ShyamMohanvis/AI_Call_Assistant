"""30+ diverse everyday English examples testing semantic understanding, accents, fillers, callbacks, corrections, and refusals."""
import pytest

from journey import Draft
from voice_language import passes_language_guard
from voice_state import VoiceCall, ground_callback


@pytest.mark.parametrize("phrase", [
    "Yes",
    "Yeah",
    "Okay",
    "Sure",
    "Alright",
    "Yeah, sounds good",
    "Okay, that's fine",
    "Um, yeah, that's right",
    "Uh, yes please, thank you",
    "Well, sounds good to me",
    "All good, thanks",
    "Spot on",
    "Yes, that is correct",
    "Yep, go ahead",
])
def test_short_informal_and_filler_confirmations(phrase):
    call = VoiceCall("confirm-variety", "pilot-001", "No answer", True, require_consent=False)
    call.assistant(call.opening, interrupted=False)
    call.caller("Delivery at three.")
    rb = call.remember(Draft(summary="Delivery at 3 PM"), read_back=True)
    call.assistant(rb, interrupted=False)
    assert call.armed
    call.caller(phrase)
    assert call.outcome == "Confirmed"


@pytest.mark.parametrize("phrase", [
    "Yeah, actually make it three instead.",
    "Wait, change that to four.",
    "No, not two, three in the afternoon.",
    "Actually, it's tomorrow, not today.",
])
def test_corrections_do_not_falsely_confirm(phrase):
    call = VoiceCall("correction-guard", "pilot-001", "No answer", True, require_consent=False)
    call.assistant(call.opening, interrupted=False)
    call.caller("Delivery at two.")
    rb = call.remember(Draft(summary="Delivery at 2 PM"), read_back=True)
    call.assistant(rb, interrupted=False)
    assert call.armed
    call.caller(phrase)
    assert call.outcome == "Abandoned"


@pytest.mark.parametrize("phrase, expected_cb", [
    ("Ring me back when she's free.", True),
    ("Give me a shout when she gets back.", True),
    ("Ask her to call me back after four.", True),
    ("Have her ring me this evening.", True),
    ("Please confirm tomorrow's delivery by two in the afternoon.", None),
    ("Tell Akua the package will reach Tema by half past three.", None),
    ("No need to call me back, just pass the message.", False),
])
def test_callback_semantics_and_deadline_distinction(phrase, expected_cb):
    call = VoiceCall("cb-semantics", "pilot-001", "No answer", True, require_consent=False)
    call.assistant(call.opening, interrupted=False)
    call.caller(phrase)
    grounded = ground_callback(Draft(summary=phrase, callback_requested=True), call.turns)
    assert grounded.callback_requested is expected_cb


@pytest.mark.parametrize("phrase", [
    "No thank you, I will not leave a message.",
    "No worries, I'll try again later.",
    "Never mind, I'll call back later.",
    "Forget it.",
    "No thanks, I'll ring her later.",
])
def test_natural_refusal_phrases(phrase):
    call = VoiceCall("refusal-variety", "pilot-001", "No answer", True, require_consent=False)
    call.assistant(call.opening, interrupted=False)
    assert call.caller(phrase) is None
    assert call.outcome == "Declined"
    assert not call.turns


@pytest.mark.parametrize("utterance", [
    "Hello, uh, this is Arjun from Bengaluru, tell Akua meeting shifted to four thirty.",
    "Chale, tell Akua say I go pass by Tema at half past two.",
    "Hiya, it's Priya, um, kindly confirm the appointment next Tuesday.",
    "Yeah mate, just let her know the invoice is sorted, cheers.",
    "Hey, uh, it's Kwɔfi, make it three instead of two, thanks.",
    "Um, delivery... tomorrow morning... around ten-ish, okay?",
])
def test_accented_informal_and_imperfect_english_passes_guard(utterance):
    assert passes_language_guard(utterance)
