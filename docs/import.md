# Importing songs you already have

Use **Import** to bring an existing, messy music folder into the TrackDigger library, filed the
same way as everything else: `Artist/Album (Year)/NN - Title.mp3`, with tags and covers.

Your folder is **only read**. Songs are copied, so the original folder stays as an archive.

## Steps

1. Open TrackDigger and click **Import** (or run `trackdigger import "<folder>" --preview`).
2. Paste the folder path, for example `/Users/you/Music/old music folders`, and click **Preview**.
   Nothing is copied yet. The preview shows how many songs go under artists, how many go to
   Mixes, how many wait in Review, how many are skipped as duplicates and how many are converted.
3. Check the lists and correct what you disagree with. Nothing is copied until you click Import:
   - **Mixes:** each folder has an "own artist" box. Tick it and type the artist (it starts with
     the folder's name) to file all of that folder's songs under that artist.
   - **Possible duplicates:** each one shows its length, size and which file it matches. Tick the
     ones you want to import anyway.
   - **Will wait for review** and **Filed by artist** list where each song goes and why.
4. Click **Import the songs as shown above**. The log shows each song. You can pause or stop, and a later run continues
   where it stopped.
5. Open **Review** for the songs it wasn't sure about, fix the name if needed and approve them.
   The next import or sync files them.

Command line: `trackdigger import FOLDER` (add `--preview` to only look).

## How it decides

- **Tags first.** A song with an artist and title in its tags keeps them. Good tags are never
  overwritten.
- **Then the file name and folder.** `Artist - Title`, `01 Title` inside an artist's folder,
  `Title  Artist` and `Title by Artist` are recognised when a folder follows one pattern.
- **Clear artist** means the song is filed under that artist. **No clear artist** goes to
  `Mixes/<folder name>`.
- **Not sure** goes to Review with a best guess. Covers, live versions and bracketed credits are
  kept as they are named, and are never auto-approved when the name looks doubtful.
- **Album, year and cover** that the file lacks are looked up (MusicBrainz, then Deezer and
  iTunes) only if they are the same recording. The name itself never comes from a search result.
- **Duplicates** are skipped only when they are certainly the same recording: same artist and
  title (brackets included) and the same length. A live version is not a duplicate of the studio
  one.
- **WMA, M4A and other formats** are converted to MP3. MP3 files are copied without re-encoding.

## Running it again

Each file is recognised by its content, so a second import only handles new files. Songs that
failed are retried.
