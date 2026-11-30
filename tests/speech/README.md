# Speech samples

`en.ogg`, `de.ogg` and `uk.ogg` are one sentence of FLEURS read by a native speaker in each
language: sentence 1577 of the `dev` split, "That didn't seem to make sense to me; it
certainly wasn't fair."

| File | FLEURS file |
|---|---|
| `en.ogg` | `en_us/5682670818231670031.wav` |
| `de.ogg` | `de_de/10391130436992033127.wav` |
| `uk.ogg` | `uk_ua/10676664888465765869.wav` |

FLEURS: Conneau et al., "FLEURS: Few-shot Learning Evaluation of Universal Representations
of Speech", 2022, [google/fleurs](https://huggingface.co/datasets/google/fleurs), licensed
under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Changed here: 1.5 seconds
of silence put before the speech, so that its first phrase has an offset, and the audio
encoded as Opus at 24 kbit/s.

`two-minutes-en.ogg` is fifteen sentences of the same split read in English, one after
another with half a second between them, encoded as Opus at 16 kbit/s: long enough that a
recognition cancelled in it has segments left to skip. The FLEURS files, in order, from
`en_us/`: 10010138729160973689, 10035998729701048400, 1009709090964908274,
10098964113747380446, 10146705666908229607, 10238777279729691182, 10280794863324544626,
10290896634244679159, 10305808618795196942, 10312254140358477897, 10354232920158081925,
10408474834696432538, 14159306883861268418, 5546513999592253497, 5682670818231670031.

`silence.ogg` is four seconds of digital silence.
