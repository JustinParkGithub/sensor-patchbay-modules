# guitar_notes

Guitar notes from an ESP32 guitar tuner (ESP-IDF, PCM1808 ADC → pitch
detection), read over USB serial at 115200 baud.

The firmware prints the nearest note name, one per line, when a new note has
held for a couple of analysis frames:

```
Guitar tuner ready (ESP32, I2S 48000 Hz, analysis 24000 Hz).
E2
A#3
```

A note is printed once when it starts, not while it rings, and again after
silence. Flat spellings (`Bb3`) are accepted too. Every other line is ignored.

## Ports

| port | type | what |
|---|---|---|
| `note.E2` … `note.E6` | event | one gate per note across the neck (open low E to the 24th fret on the high E). Sharps are spelled `s`: `note.Cs3` is C#3 |
| `note.active` | event | any note is up |
| `pitch.midi` | scalar | MIDI number of the current note (E2 = 40), 0 when none |
| `pitch.hz` | scalar | equal-tempered frequency of that note |
| `fret` | scalar | fret of that note on an E string (E2 = 0, E6 = 48) |

A printed note's gate stays up for `hold` seconds (default 0.12), or until a
different note is printed, so one pluck is one key tap. Plucking the same note
again while it is up drops the gate for one tick, so the key is pressed again.

## Options

| arg | default | |
|---|---|---|
| `port` | auto | serial device; empty picks the first CP210x / CH34x / FTDI / Espressif board |
| `baud` | 115200 | the firmware's console baud rate |
| `hold` | 0.12 | seconds a note stays up after it's printed |

Only one program can hold the serial port: close `pio device monitor` first.

## Preset: `guitar-fretboard`

The open string and frets 1–3 of every string, laid out like a chord chart:
each keyboard column is a string, low E on the left, and each row is a fret,
with the open string on the number row.

| fret | low E | A | D | G | B | high E |
|---|---|---|---|---|---|---|
| open | `1` E2 | `2` A2 | `3` D3 | `4` G3 | `5` B3 | `6` E4 |
| 1 | `q` F2 | `w` A#2 | `e` D#3 | `r` G#3 | `t` C4 | `y` F4 |
| 2 | `a` F#2 | `s` B2 | `d` E3 | `f` A3 | `g` C#4 | `h` F#4 |
| 3 | `z` G2 | `x` C3 | `c` F3 | `v` A#3 | `b` D4 | `n` G4 |

The tuner only knows the pitch, not the string, so a pitch that two strings
share would map to the lower string's key. In standard tuning frets 0–3 never
overlap, so every key is used. Notes outside the chart (G#2, C#3, F#3, D#4,
and anything above G4) press nothing.
