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

Frets 1–3 of every string run down the keyboard like a chord chart, one
column per string with low E on the left. The open strings sit on the right
hand, and a few higher notes drive the arrow keys and PANIC.

| fret | low E | A | D | G | B | high E |
|---|---|---|---|---|---|---|
| open | `u` E2 | `i` A2 | `o` D3 | `p` G3 | `j` B3 | `k` E4 |
| 1 | `q` F2 | `w` A#2 | `e` D#3 | `r` G#3 | `t` C4 | `y` F4 |
| 2 | `a` F#2 | `s` B2 | `d` E3 | `f` A3 | `g` C#4 | `h` F#4 |
| 3 | `z` G2 | `x` C3 | `c` F3 | `v` A#3 | `b` D4 | `n` G4 |

| note | key |
|---|---|
| A4 | `left` |
| A#4 | `down` |
| B4 | `right` |
| D5 | `up` |
| C#6 | PANIC on / off (`sys/panic.toggle`) |

The tuner only knows the pitch, not the string, so a pitch that two strings
share would map to the lower string's key. In standard tuning frets 0–3 never
overlap. Notes not listed here press nothing.

## Preset: `guitar-ps4`

The guitar as a PS4-style controller on the keyboard, for games and emulators
that take keyboard input (no virtual gamepad appears to the system). One string
per part of the pad, open string and frets 1–3:

| string | open | fret 1 | fret 2 | fret 3 |
|---|---|---|---|---|
| low E: mouse | ↑ | ↓ | ← | → |
| A: left stick | `w` | `s` | `a` | `d` |
| D: left shoulder | L1 `q` | L2 `1` | L3 `f` | — |
| G: middle | Share `tab` | Options `enter` | Touchpad `t` | — |
| B: right shoulder | R1 `e` | R2 `3` | R3 `r` | — |
| high E: face | △ `i` | ○ `l` | × `k` | □ `j` |

The low E string moves the mouse instead of pressing keys: each pluck
nudges the cursor about 160 px (600 px/s for the note's gate plus a 150 ms
`hold`). Tune the distance with the `scale` and `hold` nodes on those four
cables.

Frets 0–3 hold 24 distinct pitches in standard tuning, so no two buttons share
one. Higher frets would (fret 5 is the next string's open note). The tuner can
still read a low note an octave up, and seven mapped notes have a mapped octave
(E2 mouse ↑ / E3 L3, G2 mouse → / G3 Share, A2 W / A3 Touchpad, B2 A / B3 R1, C3 D / C4 R2,
E3 L3 / E4 △, G3 Share / G4 □): if one misfires, move it to a free spot
(F3, A#3 or D4).

