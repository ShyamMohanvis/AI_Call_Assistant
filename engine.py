"""Deterministic demo logic. No carrier, SMS or outbound calling integration."""
from datetime import datetime, timezone
import re, uuid

SCENARIOS = {
 'Delivery confirmation': {'name':'Daniel','number':'+233 20 XXX 4821','reason':'Please confirm the delivery of our office equipment before 2 PM today.','callback':'Before 2 PM today','urgent':True},
 'Appointment reminder': {'name':'Ama','number':'+233 24 XXX 1032','reason':'I am calling to confirm tomorrow’s appointment.','callback':'Today','urgent':False},
 'Personal callback': {'name':'Kwame','number':'+233 55 XXX 7405','reason':'Please call me back when you are free.','callback':'When available','urgent':False},
}
TRIGGERS = ['No answer','Busy','Unreachable','Answered normally']
QUESTIONS = ["Hello. I’m an automated AI call assistant. The subscriber is unavailable. Your message will be transcribed and shared with them. Do you agree to continue?", "Thank you. May I have your name?", "What would you like me to tell the subscriber?", "Is your message urgent, and when should they call you back?", "Let me confirm your message: {reason} Callback preference: {callback}. Is that correct?"]

def priority(text):
    # Conservative heuristic, never a safety or emergency classification.
    t = text.lower()
    if re.search(r'\b(not urgent|no urgency|non-urgent)\b',t): return 'Normal'
    return 'Urgent (caller indicated)' if re.search(r'\b(urgent|asap|immediately|emergency|right away)\b',t) else 'Normal / unspecified'

def make_record(name, reason, callback, urgent, trigger, number='Withheld / unknown', duration=0, mode='Interactive', subscriber='Pilot subscriber 001'):
    if trigger not in TRIGGERS[:3]: raise ValueError('Only diverted calls produce a message')
    if not name.strip() or not reason.strip(): raise ValueError('Name and message required')
    return {'id':uuid.uuid4().hex[:8], 'time':datetime.now(timezone.utc).isoformat(timespec='seconds'), 'subscriber':subscriber,'caller':name.strip(), 'number':number, 'reason':reason.strip(), 'callback':callback.strip() or 'Not specified', 'priority': 'Urgent (caller indicated)' if urgent else 'Normal / unspecified', 'trigger':trigger, 'duration':max(0,int(duration)), 'status':'Simulated SMS queued', 'mode':mode, 'read':False}

def scripted_record(scenario, trigger, subscriber='Pilot subscriber 001'):
    s=SCENARIOS[scenario]
    return make_record(s['name'],s['reason'],s['callback'],s['urgent'],trigger,s['number'],48,'Scripted demo',subscriber)

def sms_preview():
    return 'Personal AI Call Assistant: You have a new missed-call message. Sign in to your secure inbox to view it. (Demo — no SMS sent.)'

def assistant_question(step, fields):
    return QUESTIONS[step].format(reason=fields.get('reason',''),callback=fields.get('callback','Not specified'))
