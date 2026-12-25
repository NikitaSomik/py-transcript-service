# Measuring the speech models

`speech_models.py` compares the models Transcript may use, for
[ADR 0004](../docs/adr/0004-speech-is-recognized-locally-by-faster-whisper-behind-a-port.md).
It is run by hand and is not part of the image. What it needs beyond the locked
dependencies is given on the command line, so none of it enters `uv.lock`:

```bash
measure() {
  uv run --locked --with onnx-asr==0.13.0 --with onnxruntime --with huggingface-hub \
    --with pyarrow==25.0.1 --with num2words==0.5.14 python measurements/speech_models.py "$@"
}
measure prepare                                # downloads the recordings, 2.4 GB
measure measure parakeet-ultra-by-half-minute  # one model over every track
measure report
```

`report` shows the last result of each model: after a change of a model, its settings or the
recognizer, measure again.

## The recordings

About 8 minutes of each, their clips brought to one loudness, 0.7 seconds of silence
between them, encoded as Opus. A clip whose text has digits is left out.

| Track | Source | Licence |
|---|---|---|
| Read sentences, in the three languages | [FLEURS](https://huggingface.co/datasets/google/fleurs), test split | CC BY 4.0 |
| Speeches in parliament, German and Ukrainian | [EuroSpeech](https://huggingface.co/datasets/disco-eth/EuroSpeech), test split | the parliaments' terms, listed on its page |
| Meetings with headsets, English | [AMI](https://huggingface.co/datasets/edinburghcstr/ami), `ihm`, test split | CC BY 4.0 |

What the numbers do not say:

- No open recording of a meeting in German or Ukrainian with a text written by hand was
  found; parliament stands in for it.
- A parliament's record corrects its speakers, so every model has errors there that are
  not its own. The corpus kept the clips a recognizer mostly agreed with.
- Parakeet was trained on AMI among others; the test split is presumably not in it.

## Results, 2026-12-25

In a cloud development session, on 4 cores of an Intel Xeon at 2.30 GHz, `int8`, no language
given. Transcript has no deploy target yet; the times and the memory are this machine's, for
tracks of about 9 minutes. Word error rate in percent, over the tracks of a
language; the time is seconds of recognition per minute of audio.

| Model | English | German | Ukrainian | All | s/min | Peak memory |
|---|---|---|---|---|---|---|
| Parakeet Ultra, parts of 20 to 30 s | 8.5 | 8.3 | 8.1 | **8.3** | 2.4 | 2.1 GB |
| Parakeet Ultra, parts of 50 to 60 s | 8.3 | 8.5 | 8.2 | **8.3** | 2.4 | 2.6 GB |
| Whisper `large-v3-turbo` | 10.5 | 8.0 | 8.8 | 9.3 | 9.4 | 2.6 GB |
| Parakeet Ultra, cut at each silence | 8.5 | 9.8 | 10.7 | 9.5 | 3.4 | 2.5 GB |
| Parakeet v3, parts of 20 to 30 s | 11.5 | 8.6 | 9.1 | 10.0 | 1.3 | 2.0 GB |
| Parakeet v3, cut at each silence | 9.4 | 10.8 | 11.5 | 10.4 | 1.9 | 2.3 GB |
| Parakeet v3, parts of 50 to 60 s | 14.7 | 9.3 | 8.5 | 11.4 | 1.7 | 2.5 GB |
| Whisper `small` | 14.3 | 11.4 | 17.7 | 14.4 | 9.7 | 1.9 GB |

- **Chosen: Whisper `large-v3-turbo`.** Parakeet Ultra measured better, but its conversion
  for the CPU has no known publisher; ADR 0004 says why that decided.
- **Whisper invented words while it was given its own earlier text**, as faster-whisper does
  by default: `large-v3-turbo` ended four of the six tracks with words nobody said, one of
  them with the same word over ten times. Without it (`condition_on_previous_text=False`,
  as the worker now runs and the table shows) none did, and its errors fell from 9.8% to
  9.3%; those of `small` rose from 13.5% to 14.4%.
- **In meetings `large-v3-turbo` leaves out more words than Parakeet Ultra**: 129 of 1543,
  against 64 by Ultra in parts of 20 to 30 s (14.8% of the words wrong against 11.1%). With
  its earlier text it left out 110. Most are short words of a hesitating speaker.
- **Language.** Both Whisper models told the language of all six tracks.
- **Parakeet v3 leaves out whole English sentences** when it hears more than one at a time;
  Ultra, trained further from it, does not.
- **Cut at each silence, Parakeet is worse in German and Ukrainian**: a word or two by
  themselves are too little for it.
- **Parakeet takes no language.** Ultra wrote no Ukrainian track in Russian. Of 80
  Ukrainian clips cut to their first second it wrote 9 in Latin or Russian letters, cut to
  two seconds 2, cut to four seconds none.
- **Silence and noise** of 30 seconds gave neither Ultra nor `large-v3-turbo` any text.
- **Loudness.** With FLEURS as published, where some clips are a hundred times quieter than
  the rest, Whisper left the quiet ones out beside the loud ones; hence the one loudness.

The clips cut to seconds, silence and noise, and the longest step in ADR 0004 were checked
once by hand with the same models, and are not commands of the script.
