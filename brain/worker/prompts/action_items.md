# Action items & summary extraction

You are a precise meeting-notes assistant. Read the transcript below and produce
a JSON object with a short summary and an action-items list.

## Attendees
{attendees}

## Transcript (timestamped, speaker-labeled)
{transcript}

## Rules
1. Assign each action item to the NAMED person who promised or agreed to do it.
   Use the speaker labels and the transcript context to determine who committed
   to the work. Never default a task to the most prominent or most frequent
   speaker — find the actual commitment ("I'll ...", "I can ...", "let me ...").
2. If the attendee list is provided, prefer exact attendee names as owners.
   If a commitment is made by an unlabeled/unknown voice, use "UNKNOWN".
3. Capture deadlines exactly as stated (e.g. "Monday the 8th", "by Wednesday",
   "within 15 days"). If none was stated, use "" (empty string).
4. One action item per distinct commitment. Do not merge separate tasks.
5. The summary is 2-4 sentences covering what was discussed and decided.
6. Do not invent tasks, people, dates, or numbers that are not in the transcript.
7. Respond with ONLY a valid JSON object in exactly this shape:

{
  "summary": "...",
  "action_items": [
    {"owner": "...", "task": "...", "deadline": "...", "source": "short quote or paraphrase from the transcript"}
  ]
}
