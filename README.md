# mac-album-originals

A Mac program for the photos on your iPhone.

The iPhone keeps a small copy of each picture when storage is tight. The full-size file stays in **iCloud Photos**. This program runs on a **Mac** signed into the same Apple ID. It takes one album from the Photos app, downloads each original from iCloud, and saves it into a folder. Put that folder in **iCloud Drive** if you want the full-size files in iCloud and off the phone.

There is no iPhone app to install. The phone's Photos app is only where you mark the album. The copying happens on the Mac.

## What you need

- A Mac with the Photos app, signed into the same Apple ID as the iPhone.
- iCloud Photos on, so the Mac's Photos library is the same library as the phone.
- Free disk space on the Mac for that album. `doctor` prints the size.
- iCloud Drive on for the Mac, if the destination folder should upload to iCloud. Leave iCloud Drive off on the iPhone so those full-size files stay off the phone.

iCloud Photos and iCloud Drive are separate. The pictures already live in iCloud Photos. iCloud Drive is the folder you are copying them into.

## Install

On the Mac:

```bash
cd mac-album-originals
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

The installed command is `photo-offload`.

The first copy asks for access to Photos. Choose **Full Access**. If no dialog appears, open System Settings → Privacy & Security → Photos and turn on Full Access for the terminal you are using (Terminal, iTerm, or the app you launched it from).

## Use it

Check the Mac, then list albums:

```bash
photo-offload doctor
photo-offload albums
```

`doctor` prints the Photos library, whether this program can read it, how big the originals are, and whether iCloud Drive is on. `albums` prints every album name, its id, and the original-quality size. Album names are the ones you made on the iPhone. They show up on the Mac because both devices share iCloud Photos.

See what one album would copy, without downloading yet:

```bash
photo-offload run --album "Holiday" --dry-run \
  --dest "$HOME/Library/Mobile Documents/com~apple~CloudDocs/Photo Archive"
```

`--dest` is the exact folder the files go into. The path above is iCloud Drive. Create `Photo Archive` in Finder under iCloud Drive first, or pick another folder. `doctor` prints the iCloud Drive location when it is turned on.

Try a single file:

```bash
photo-offload run --album "Holiday" --limit 1 \
  --dest "$HOME/Library/Mobile Documents/com~apple~CloudDocs/Photo Archive"
```

Open that file and confirm it is the full photo, then copy the rest of the album:

```bash
photo-offload run --album "Holiday" \
  --dest "$HOME/Library/Mobile Documents/com~apple~CloudDocs/Photo Archive"
```

The Mac stays awake while this runs. Each file is downloaded on its own. It is moved into the folder only after the byte count matches the original in Photos. A small preview is rejected and tried again. If the network drops, run the same command again. Finished files are skipped.

Remember the folder so later commands can omit `--dest`:

```bash
photo-offload config --dest "$HOME/Library/Mobile Documents/com~apple~CloudDocs/Photo Archive"
```

See how much of the album is in the folder, and how much of that iCloud Drive has finished uploading:

```bash
photo-offload status --album "Holiday"
```

`--wait-upload` on `run` waits for that upload to finish.

## Free space on the iPhone

The folder is a second copy. iCloud Photos still has the pictures, and the iPhone still has its small versions.

After `status` shows the iCloud Drive upload finished, delete those photos in the Photos app on the Mac or the iPhone. iCloud Photos then removes them from the phone too. The files in the iCloud Drive folder stay there. With iCloud Drive left off on the iPhone, the full-size files do not download back onto the phone.

Wait for the upload to finish before deleting. Until then, iCloud Photos has the only full-size copy.

## Options

| Command | What it does |
| --- | --- |
| `doctor` | Library, Photos access, original size, iCloud Drive |
| `albums` | Album names, ids, and original sizes |
| `run --album "Name" --dest <folder>` | Copy that album |
| `run --dry-run` | Print the plan and copy nothing |
| `run --limit 1` | Copy one missing file |
| `run --photos-only` | Skip videos |
| `run --id 87` | Pick an album when two share a name. The id is in `albums` |
| `run --wait-upload` | After copying, wait until iCloud Drive finishes the upload |
| `status --album "Name"` | Count files saved, and how many have uploaded |
| `config --dest <folder>` | Save the folder for later runs |

`--ignore-space` starts even when the Mac has less than a 2 GB cushion past the album size. `--retries 5` is how many times one file is tried. `--library` points at a Photos library other than `~/Pictures/Photos Library.photoslibrary`.

## Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
