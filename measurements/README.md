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

On 4 CPU cores, `int8`, no language given. Word error rate in percent, over the tracks of a
language; the time is seconds of recognition per minute of audio.

| Model | English | German | Ukrainian | All | s/min | Peak memory |
|---|---|---|---|---|---|---|
| Parakeet Ultra, parts of 20 to 30 s | 8.5 | 8.3 | 8.1 | **8.3** | 2.4 | 2.1 GB |
| Parakeet Ultra, parts of 50 to 60 s | 8.3 | 8.5 | 8.2 | **8.3** | 2.4 | 2.6 GB |
| Parakeet Ultra, cut at each silence | 8.5 | 9.8 | 10.7 | 9.5 | 3.4 | 2.5 GB |
| Whisper `large-v3-turbo` | 11.3 | 8.4 | 9.0 | 9.8 | 11.2 | 2.8 GB |
| Parakeet v3, parts of 20 to 30 s | 11.5 | 8.6 | 9.1 | 10.0 | 1.3 | 2.0 GB |
| Parakeet v3, cut at each silence | 9.4 | 10.8 | 11.5 | 10.4 | 1.9 | 2.3 GB |
| Parakeet v3, parts of 50 to 60 s | 14.7 | 9.3 | 8.5 | 11.4 | 1.7 | 2.5 GB |
| Whisper `small` | 12.4 | 10.9 | 17.6 | 13.5 | 11.6 | 1.7 GB |

- **Chosen: Whisper `large-v3-turbo`.** Parakeet Ultra measured better, but its conversion
  for the CPU has no known publisher; ADR 0004 says why that decided.
- **Parakeet v3 leaves out whole English sentences** when it hears more than one at a time;
  Ultra, trained further from it, does not.
- **Cut at each silence, Parakeet is worse in German and Ukrainian**: a word or two by
  themselves are too little for it.
- **Parakeet takes no language.** Ultra wrote no Ukrainian track in Russian. Of 80
  Ukrainian clips cut to their first second it wrote 9 in Latin or Russian letters, cut to
  two seconds 2, cut to four seconds none.
- **Silence and noise** of 30 seconds gave Ultra no text.
- **Loudness.** With FLEURS as published, where some clips are a hundred times quieter than
  the rest, Whisper left the quiet ones out beside the loud ones; hence the one loudness.
