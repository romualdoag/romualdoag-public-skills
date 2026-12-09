# Recovery from cards and disks

Use when files are deleted, the card asks to be formatted, files are 0 bytes /
all zeros (`ZEROED`), or `NOT_MEDIA` on files that came from a card.

**Stop using the device now.** Every write (new photos, "repair" prompts from
the OS, chkdsk/First Aid) can overwrite what is recoverable. Do not format.
Recovered files go to a **different** disk.

## 1. Identify the device (read-only)

```bash
diskutil list                 # macOS  -> e.g. /dev/disk4
lsblk -o NAME,SIZE,MODEL      # Linux  -> e.g. /dev/sdb
```
Confirm with the user which device is the card (size/model). Getting this
wrong can destroy data. On macOS use `/dev/rdiskN` for speed and unmount first
(`diskutil unmountDisk /dev/diskN`) - unmount, never erase.

## 2. Image it with ddrescue (needs sudo - ask the user to run it)

```bash
sudo ddrescue -d -n /dev/rdiskN card.img card.map     # fast pass, skip bad areas
sudo ddrescue -d -r3 /dev/rdiskN card.img card.map    # retry bad areas 3x
```
The map file lets the copy resume. Destination needs free space ≥ card size.
Device input is only read.

## 3. Carve with PhotoRec on the image

```bash
photorec /log /d recovered/ card.img
```
Interactive (text UI): choose the partition (or "Whole disk"), file system
type, "Free" (deleted only) or "Whole", then confirm the destination. In
`[File Opt]` you can limit to jpg/mov/mp4/etc. Because it is interactive, ask
the user to run it in their own terminal (in Claude Code: `! photorec ...`;
in other agents, a separate terminal window) and
describe each screen.

Results land in `recovered.1/`, `recovered.2/` ... with generic names
(`f12345.jpg`). File names and folders are lost; dates usually survive in
EXIF/QuickTime metadata:
```bash
exiftool -r -d '%Y-%m-%d_%H%M%S%%-c.%%e' '-FileName<CreateDate' recovered.1/   # renames IN the recovered copy only
```
Then run `diagnose.py` on recovered videos/photos - fragmented files may need
the playbooks in video.md / images.md (videos frequently come back with a
missing index -> untrunc).

## 4. Partition/file system recovery

If the whole partition vanished, `testdisk card.img` can find and rewrite the
partition table *in the image*, after which files can be copied with names.
Never let TestDisk write to the original device without the user's explicit
decision.

## When to stop

Clicking/not detected hardware, physically broken cards, or SSDs with TRIM
(deleted data is wiped quickly) - recommend a professional lab instead of
repeated attempts.
