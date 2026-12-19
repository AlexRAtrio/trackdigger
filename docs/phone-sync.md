# Getting your library onto your phone

TrackDigger writes a normal folder of MP3s (by default `~/Music/TrackDigger`). To keep a copy on
your phone you use [Syncthing](https://syncthing.net): a free tool that copies a folder between
your own devices, directly, with no cloud account. TrackDigger sets most of it up for you.

How it works:

- The computer is the master copy. The phone **only receives**. Deleting or editing a song on
  the phone never changes the library.
- A new song reaches the phone about a minute after TrackDigger writes it, whenever the computer
  is awake and the phone is online (see "Wi-Fi or mobile data" below).
- A song you delete or move on the computer is deleted or moved on the phone too.
- The app's private folder (`.trackdigger`: its database and the raw downloads) is **not**
  copied, so the phone only gets music.

## One-time setup

### 1. On the computer: install and start Syncthing

macOS (Homebrew):

```sh
brew install syncthing
brew services start syncthing
```

Windows: `winget install Syncthing.Syncthing`, or download it from
<https://syncthing.net/downloads/>, then start it. Linux: install the `syncthing` package, then
`systemctl --user enable --now syncthing`.

Do **not** install the menu-bar app `syncthing-app` instead. It is only a remote control for an
already-running Syncthing and asks for an API key; you don't need it.

You can check it is running by opening <http://127.0.0.1:8384>. Syncthing may suggest setting a
username and password for that page: do.

### 2. In TrackDigger: open the **Phone** tab

Start TrackDigger as usual (`trackdigger`). When it starts, it finds Syncthing by itself and
shares your library folder as **Send Only**, leaving out `.trackdigger`. The **Phone** tab shows
what it did. If it says the library isn't shared yet, press **Share my library with Syncthing**.

(If you already made a folder for the library by hand in Syncthing's own page, TrackDigger
reuses it and just makes sure it is Send Only and leaves out `.trackdigger`.)

### 3. On the phone (Android): install Syncthing-Fork

1. Install the [F-Droid](https://f-droid.org) app, then install **Syncthing-Fork** from it
   ([direct page](https://f-droid.org/en/packages/com.github.catfriend1.syncthingfork/)). A
   simpler alternative is [BasicSync](https://f-droid.org/en/packages/com.chiller3.basicsync),
   which runs the same engine.
2. Open it and allow what it asks for: **All files access** (to write into the Music folder) and
   exemption from battery optimization (so Android doesn't stop it).

### 4. Pair the phone with the computer

1. In TrackDigger's **Phone** tab you see a QR code: it is the computer's ID.
2. In Syncthing-Fork on the phone: **Devices → +**, scan the QR code, then save.
3. Go back to the **Phone** tab on the computer. Within a few seconds it shows
   **"A device wants to connect"** with your phone's name. Press **Accept my phone**.
   TrackDigger then shares the library with it.

If the phone never appears (different networks, QR scan not possible), open the phone app's
menu, choose **Show device ID**, and paste it into "Enter it by hand" on the Phone tab.

### 5. On the phone: accept the folder

Within about a minute, the phone app shows a notification, "Device ... wants to share folder
TrackDigger" (or an offered folder in its **Folders** tab). Tap it and set:

- **Folder path:** `/storage/emulated/0/Music/TrackDigger`
- **Folder type:** **Receive Only**

Save (checkmark, top right). The folder starts syncing. The Phone tab on the computer shows
"connected, NN% synced" for the phone.

### 6. Play it

Any offline music player works, because the tags and covers are standard. Musicolet and Poweramp
are good choices on Android. Point the player at `Music/TrackDigger` if it doesn't find the songs
by itself (some players need a manual rescan after the first sync).

## Wi-Fi or mobile data?

Both can work, but by default only Wi-Fi does, which is what you want.

- **Same Wi-Fi:** the devices find each other directly. Fast, free of data charges. This is the
  normal case, e.g. at home before a flight.
- **Mobile data:** Syncthing can also connect across the internet (through its public discovery
  and relay servers, which only see encrypted traffic), but only if the phone app is allowed to
  run on mobile data **and** the computer is on and online at that moment. It is slower through
  relays, and it uses your data plan: a full library can be gigabytes.
- In Syncthing-Fork the setting is **Settings → Run conditions**. By default it runs on Wi-Fi
  only, and not on metered Wi-Fi. Keep it that way unless you have a reason to change it. You can
  also restrict it to **charging only**.
- Once a song is on the phone, playing it needs no connection at all. That is the point: sync at
  home, listen anywhere.

## If something doesn't work

| What you see | What to do |
| --- | --- |
| Phone tab says "isn't installed" or "not running" | Run the commands in step 1, wait a few seconds; the page updates by itself. |
| Phone never shows "wants to connect" | Both devices must be on the same Wi-Fi for the first pairing. In the phone app, check that the computer appears under **Devices**. Otherwise enter the phone's ID by hand. |
| Phone says "Disconnected" | The computer is asleep or off, or the phone is off Wi-Fi. It catches up by itself later. |
| Songs arrive but have no covers or albums in the player | Rescan the player's library. The tags are in the files. |
| The phone has the old names after a rename | Wait for the sync to finish. Check the Phone tab shows 100%. |
| You want to stop syncing to a phone | Phone tab → **Stop sharing**. |

Nothing here sends your music or your account anywhere except directly to your own phone. To see
exactly what TrackDigger changes in Syncthing: one folder (ID `trackdigger-library`, Send Only,
ignoring `/.trackdigger`) and the phones you accept.
