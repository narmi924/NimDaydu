# Caption experiments

## Following a meeting with Nano on Windows

In December 2026, the Chrome extension played the complete AMI IS1008a meeting at normal speed (15 min 44 s). The previous build used Moonshine Small for live English, Parakeet v3 INT8 for the second pass and Hy-MT2-1.8B for Chinese. The new build kept Moonshine and Hy-MT2, used native Nano INT8 with a four-second review step, and let a translated fragment stay visible while the service waited for the rest of its phrase. This comparison includes those caption-handling changes. The test machine ran Windows 11 on a Core Ultra 5 125H with 32 GB RAM and Intel Arc integrated graphics. Translation was warmed up before playback. [AMI Meeting Corpus](https://groups.inf.ed.ac.uk/ami/corpus/)

| Full meeting | Previous Parakeet build | Nano build |
|---|---:|---:|
| First readable English, median / P90 | 1.53 / 5.30 s | 1.33 / 4.62 s |
| First readable Chinese, median / P90 | 4.38 / 6.97 s | 4.00 / 6.15 s |
| Final Chinese, median / P90 | 5.70 / 7.85 s | 5.08 / 7.01 s |
| Final English word error rate (WER) | 12.06% | 9.29% |
| Deleted / inserted / substituted words | 120 / 88 / 84 | 107 / 54 / 64 |
| Final captions with Chinese | 338 / 338 | 339 / 339 |
| CPU time, service + translator + Chrome | 1,906 s | 1,376 s |
| Peak working set, service + translator | 3.35 GiB | 2.99 GiB |
| Whole-system RAM above pre-start level, median / peak | 4.33 / 5.97 GiB | 4.40 / 7.14 GiB |

**How to read the times.** The recorder observed text updates in the real Chrome side panel. Latency starts at the human-annotated end of each of 2,211 words recognized by both builds. For a preview, a unique sequence of three English words identifies the row. First readable Chinese is the first time that row contains a translation, which may still change. P90 is the delay within which 90% of the matched words reached the stated display stage. WER uses all 2,421 reference words after Whisper English normalization. Both builds processed every received audio frame without a backpressure event or a failed acoustic review.

CPU seconds add time across cores and processes. Physical memory was sampled every two seconds during playback relative to the level before starting the service. Other applications contribute to that measurement. The Nano build used less service memory in both the long and short tests. The direction of the whole-machine peak differed between runs.

### Four seconds or 5.6 seconds?

AMI IS1009a, from 5:00 to 8:00, contains a useful listening test. The speaker gives a €25 selling price, a €50 million profit target and a production cost that should be below “twelve fifty euro.” Earlier cuts separated the cost from its unit or the company from its profit target. The final four-second build preserved all three facts on two replays, as did the 5.6-second build on one. The translation can use a recent selling price in the same currency to resolve a strongly supported unit-cost ceiling. The English caption retains the spoken words.

| Three-way comparison on IS1009a | Previous Parakeet build | Nano, 4 s | Nano, 5.6 s |
|---|---:|---:|---:|
| First readable Chinese, median / P90 | 4.38 / 6.75 s | 3.64 / 5.60 s | 3.91 / 7.21 s |
| Final Chinese, median / P90 | 5.41 / 7.52 s | 4.73 / 7.24 s | 5.37 / 7.89 s |
| English WER, 362 reference words | 24.03% | 18.51% | 18.51% |
| CPU time | 386 s | 233 s | 226 s |

The timing rows use the 279 words shared by all three builds. Four seconds gave the earliest readable Chinese across those words. Individual lines varied. For example, the very first Chinese line after playback started appeared at 13.54, 14.27 and 10.42 seconds respectively. Shorter review windows do not make every first line appear sooner.

A separate back-to-back replay used the **same caption handling** for Parakeet and four-second Nano. On 270 shared words, first-readable Chinese P90 was 7.15 versus 6.22 s, while final Chinese P90 was 8.12 versus 8.26 s. CPU time was 435 versus 244 s. The service and translator peaked at 2.85 versus 2.52 GiB. Whole-system RAM rose by 3.31 versus 3.09 GiB at the median and 3.50 versus 3.38 GiB at peak. These short runs show why the Windows default favors what people can already read and why final-caption latency is reported separately.

### What changed inside Nano?

The native decoder quantizes weights to INT8 and tests up to three candidate tokens from the existing Moonshine draft in a batch. It accepts tokens that match Nano’s own acoustic decoding and uses Nano’s choice at the first disagreement. Across 44 captured audio windows, the native batched and single-token INT8 decoders produced identical text and word timestamps. [Native implementation and license](../local-service/native/nano/) · [Cohere Nano model card](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano)

| Earlier WSL prototype, same 44 windows | Total review time |
|---|---:|
| Original floating-point Nano | 35.45 s |
| Floating point with draft verification | 36.27 s |
| Dynamic INT8 | 16.74 s |
| INT8 with batched verification | 14.98 s |

In the prototype, peak refiner-process memory fell from 2.60 to 0.63 GiB. On 150 EdAcc accented-conversation clips with 4,891 normalized reference words, Parakeet made 701 errors (14.33%). Both original Nano and single-token INT8 Nano made 506 (10.35%). Both Nano versions reached the decoder limit on the same stuttered 3.73 s clip. The browser replay still produced a caption, but changed “I just wanna say” to “I don't know what to say.” These are offline clip scores and prototype process measurements. The tables above measure the Windows application. [EdAcc corpus](https://huggingface.co/datasets/edinburghcstr/edacc)

Before the native port, two three-minute Chrome replays ran the 5.6-second Nano refiner in WSL alongside the Windows app. Each pair below goes from the previous Parakeet build to that prototype. Final Chinese P90 improved on one excerpt and rose on the other. This prompted the separate native test on the complete IS1008a meeting.

| AMI excerpt | English WER | Final Chinese P90 | Total process CPU time |
|---|---:|---:|---:|
| ES2004a, 9:40–12:40 | 20.27% → 15.37% | 7.69 → 7.50 s | 530 → 330 s |
| IS1009a, 5:00–8:00 | 24.03% → 19.89% | 7.51 → 7.71 s | 386 → 212 s |

## Continuous speech and hour-long capture

In November 2026 the Parakeet pipeline began reviewing continuous audio across draft boundaries, and Moonshine stopped copying all historical audio whenever it refreshed a draft. The three-minute Chrome comparison below used AMI ES2004a, 9:40–12:40, with 610 reference words. Both revisions recognized 448 of the same words. [Implementation and results](https://github.com/narmi924/NimDaydu/pull/1)

| ES2004a excerpt | Earlier revision | Revised continuous-audio pipeline |
|---|---:|---:|
| Final Chinese, median / P90 from annotated word end | 7.58 / 15.29 s | 5.42 / 7.48 s |
| Deleted words | 111 | 87 |
| English WER | 23.28% | 23.11% |

On a separate 2,018-word annotated section of IS1009a, WER went from 34.09% with v0.6 to 22.75%. A standalone accented-speech comparison in that round moved the other way, from 15.92% to 16.23%. In a one-hour Chrome replay of AMI recordings, the revised Parakeet build processed all 45,115 audio frames and saved matching Chinese translations for all 1,247 final captions. The one-hour run measured continuity and completeness. Its full hour was not scored for WER.

## Choosing a live recognizer and translator

In October 2026, single-threaded ONNX Runtime cut Moonshine Small’s time to its first draft from 1.080 s to 0.655 s on a 20.6-second spoken sample. On 160 LibriSpeech clips from 11 speakers, Small and Medium streaming models had WERs of 5.76% and 5.09%. Parakeet reviewing whole files scored 3.05%. On the same **40-clip subset**, Small alone scored 4.20% and Small drafts with a Parakeet second pass scored 2.40%. Small could keep showing words while a second model checked the audio. This read-speech WER used lowercase text and punctuation removal, which differs from the later meeting evaluation. [Original ASR tables](dev/benchmarks.md#公开语音准确率) · [Evaluation code](../local-service/evaluate_asr.py)

The translation comparison used 118 private Discord caption lines with one hand-written reference per line and a 171-passage public WMT24++ subset (111 speech and 60 social passages). COMET-22 scores are shown on a 0–100 scale, where higher is better. The timing column measures translating an already recognized Discord line. OPUS ran on the CPU and the Q4 models ran on Intel Arc. [Translation trials, including quantization and context variants](dev/benchmarks.md#翻译hy-mt15-18b-取代-opus-mt) · [WMT24++](https://huggingface.co/datasets/google/wmt24pp)

| Translator | Discord COMET | WMT24++ COMET | Discord time per line, median / P90 |
|---|---:|---:|---:|
| OPUS-MT | 73.9 | 71.2 | 0.06 / 0.14 s |
| HY-MT1.5-1.8B Q4 | 81.3 | 85.8 | 0.49 / 0.88 s |
| HY-MT1.5-1.8B Q4, four CPU threads | 81.3 | — | 0.70 / 1.17 s |
| HY-MT1.5-1.8B Q8 | 81.0 | 85.6 | 0.94 / 1.65 s |
| HY-MT1.5-7B Q4 | 82.5 | — | 1.66 / 2.89 s |
| TranslateGemma 4B Q4 | 80.1 | — | 1.18 / 1.75 s |

The 7B model gained 1.2 Discord COMET points over the 1.8B Q4 model and took 3.4 times as long per line at the median. Giving the 1.8B model the previous two lines reduced its Discord score to 77.4 because it sometimes translated those lines again. The current application uses Hy-MT2, which was not part of this COMET comparison. Earlier service, streaming, translation-recovery and browser measurements are in the [versioned benchmark record](dev/benchmarks.md).
