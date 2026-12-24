package app.trackdigger.player

import android.content.Context
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.media.audiofx.Equalizer
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.session.MediaSession
import androidx.media3.session.MediaSessionService
import androidx.media3.session.SessionCommand
import androidx.media3.session.SessionResult
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture
import com.google.common.util.concurrent.MoreExecutors
import java.util.concurrent.Executors
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

/**
 * Plays the music. As a MediaSessionService it gives the lock screen, the notification,
 * Bluetooth and headset buttons for free, and keeps playing when the app is closed.
 */
class PlaybackService : MediaSessionService() {
    private var session: MediaSession? = null
    private lateinit var player: ExoPlayer
    private val handler = Handler(Looper.getMainLooper())
    private val sleepRunnable = Runnable { player.pause(); setSleep(0L) }
    private val background = MoreExecutors.listeningDecorator(Executors.newSingleThreadExecutor())
    private var equalizer: Equalizer? = null
    private var library: Library? = null
    private var libraryStamp = -1L

    /** The library as the app last opened it, reloaded when Syncthing brought a new index. */
    private fun library(): Library? {
        val tree = prefs(this).getString("folder", null)?.let(android.net.Uri::parse) ?: return null
        val stamp = Library.indexStamp(this, tree)
        if (library == null || stamp != libraryStamp) {
            library = Library.load(this, tree)
            libraryStamp = stamp
        }
        return library
    }

    private fun searchItems(query: String): List<MediaItem> {
        val lib = library() ?: return emptyList()
        return lib.resolve(query, PlaylistStore(this).all).map {
            item(it.id, lib.uri(it), it.title, it.artistName, it.album)
        }
    }

    override fun onCreate() {
        super.onCreate()
        player = ExoPlayer.Builder(this)
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(C.USAGE_MEDIA)
                    .setContentType(C.AUDIO_CONTENT_TYPE_MUSIC)
                    .build(),
                /* handleAudioFocus = */ true,
            )
            .setHandleAudioBecomingNoisy(true) // pause when headphones are unplugged
            .setWakeMode(C.WAKE_MODE_LOCAL)
            .build()
        player.addListener(object : Player.Listener {
            override fun onIsPlayingChanged(isPlaying: Boolean) {
                if (!isPlaying) saveQueue()
                if (!isPlaying && player.pauseAtEndOfMediaItems &&
                    player.playbackState != Player.STATE_BUFFERING
                ) {
                    player.pauseAtEndOfMediaItems = false // "end of song" sleep has happened
                    setSleep(0L)
                }
            }

            override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) = saveQueue()

            override fun onAudioSessionIdChanged(audioSessionId: Int) = setUpEqualizer(audioSessionId)
        })
        setUpEqualizer(player.audioSessionId)
        player.addListener(
            CarryOn(
                player,
                next = { from, last ->
                    val lib = library()
                    val (source, songs) = lib?.after(from, last, PlaylistStore(this).all) ?: (null to emptyList<Song>())
                    songs.map { item(it.id, lib!!.uri(it), it.title, it.artistName, it.album, it.genre, source) }
                },
                find = { id ->
                    library()?.let { lib ->
                        lib.byId[id]?.let { item(id, lib.uri(it), it.title, it.artistName, it.album, it.genre) }
                    }
                },
                background = { work ->
                    if (!background.isShutdown) background.execute {
                        val answer = work()
                        handler.post { if (session != null) answer() }
                    }
                },
            ),
        )
        session = MediaSession.Builder(this, player).setCallback(Callback()).build()
        restoreQueue()
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo): MediaSession? = session

    override fun onTaskRemoved(rootIntent: android.content.Intent?) {
        saveQueue()
        if (!player.playWhenReady || player.mediaItemCount == 0) stopSelf()
    }

    override fun onDestroy() {
        saveQueue()
        handler.removeCallbacks(sleepRunnable)
        equalizer?.release()
        session?.run { player.release(); release() }
        background.shutdown()
        session = null
        super.onDestroy()
    }

    private inner class Callback : MediaSession.Callback {
        override fun onConnect(
            session: MediaSession,
            controller: MediaSession.ControllerInfo,
        ): MediaSession.ConnectionResult {
            val commands = MediaSession.ConnectionResult.DEFAULT_SESSION_COMMANDS.buildUpon()
                .add(SessionCommand(SLEEP, Bundle.EMPTY))
                .add(SessionCommand(EQ, Bundle.EMPTY))
                .build()
            return MediaSession.ConnectionResult.AcceptedResultBuilder(session)
                .setAvailableSessionCommands(commands)
                .build()
        }

        override fun onCustomCommand(
            session: MediaSession,
            controller: MediaSession.ControllerInfo,
            customCommand: SessionCommand,
            args: Bundle,
        ): ListenableFuture<SessionResult> {
            if (customCommand.customAction == SLEEP) {
                sleep(args.getInt(MINUTES, -1))
                return Futures.immediateFuture(SessionResult(SessionResult.RESULT_SUCCESS))
            }
            if (customCommand.customAction == EQ) {
                prefs(this@PlaybackService).edit()
                    .putBoolean(EQ_ON, args.getBoolean(EQ_ON))
                    .putString(EQ_LEVELS, (args.getIntArray(EQ_LEVELS) ?: IntArray(0)).joinToString(","))
                    .apply()
                applyEqualizer()
                return Futures.immediateFuture(SessionResult(SessionResult.RESULT_SUCCESS))
            }
            return super.onCustomCommand(session, controller, customCommand, args)
        }

        // Items from the app carry the file in requestMetadata; rebuild them so they can play.
        // A spoken request ("play Norah Jones on TrackDigger") arrives as a search query.
        override fun onAddMediaItems(
            mediaSession: MediaSession,
            controller: MediaSession.ControllerInfo,
            mediaItems: MutableList<MediaItem>,
        ): ListenableFuture<MutableList<MediaItem>> {
            val query = mediaItems.firstNotNullOfOrNull { it.requestMetadata.searchQuery }
                ?: return Futures.immediateFuture(mediaItems.map { playable(it) }.toMutableList())
            return background.submit<MutableList<MediaItem>> { searchItems(query).toMutableList() }
        }
    }

    /**
     * The system equaliser on the player's audio. The band layout is written to the prefs so the
     * app can draw the sliders; the app sends the levels back with the EQ command.
     */
    private fun setUpEqualizer(sessionId: Int) {
        equalizer?.release()
        equalizer = null
        if (sessionId == 0) return
        try {
            val eq = Equalizer(0, sessionId)
            equalizer = eq
            val range = eq.bandLevelRange
            prefs(this).edit()
                .putString(EQ_FREQS, (0 until eq.numberOfBands).joinToString(",") { eq.getCenterFreq(it.toShort()).toString() })
                .putInt(EQ_MIN, range[0].toInt())
                .putInt(EQ_MAX, range[1].toInt())
                .apply()
            applyEqualizer()
        } catch (e: Exception) {
            equalizer = null // this phone has no equaliser; the app hides the button
            prefs(this).edit().remove(EQ_FREQS).apply()
        }
    }

    private fun applyEqualizer() {
        val eq = equalizer ?: return
        val p = prefs(this)
        val levels = p.getString(EQ_LEVELS, "")!!.split(",").mapNotNull { it.toIntOrNull() }
        try {
            for (band in 0 until eq.numberOfBands) {
                val mb = (levels.getOrNull(band) ?: 0).coerceIn(eq.bandLevelRange[0].toInt(), eq.bandLevelRange[1].toInt())
                eq.setBandLevel(band.toShort(), mb.toShort())
            }
            eq.enabled = p.getBoolean(EQ_ON, false)
        } catch (e: Exception) {
            // ignore: the effect can disappear when the audio session changes
        }
    }

    /** minutes > 0: pause after that long. 0: pause at the end of this song. -1: cancel. */
    private fun sleep(minutes: Int) {
        handler.removeCallbacks(sleepRunnable)
        player.pauseAtEndOfMediaItems = false
        when {
            minutes > 0 -> {
                handler.postDelayed(sleepRunnable, minutes * 60_000L)
                setSleep(System.currentTimeMillis() + minutes * 60_000L)
            }
            minutes == 0 -> {
                player.pauseAtEndOfMediaItems = true
                setSleep(END_OF_SONG)
            }
            else -> setSleep(0L)
        }
    }

    private fun setSleep(at: Long) = prefs(this).edit().putLong(SLEEP_AT, at).apply()

    // The queue survives the app being closed or the phone restarting.

    @Serializable
    private data class Saved(
        val id: String,
        val uri: String,
        val title: String? = null,
        val artist: String? = null,
        val album: String? = null,
        val from: String? = null,
    )

    @Serializable
    private data class SavedQueue(val items: List<Saved>, val index: Int, val position: Long)

    private fun saveQueue() {
        if (!::player.isInitialized) return
        val items = (0 until player.mediaItemCount).map { player.getMediaItemAt(it) }.mapNotNull {
            val uri = it.localConfiguration?.uri ?: it.requestMetadata.mediaUri ?: return@mapNotNull null
            Saved(
                it.mediaId, uri.toString(), it.mediaMetadata.title?.toString(),
                it.mediaMetadata.artist?.toString(), it.mediaMetadata.albumTitle?.toString(),
                CarryOn.source(it),
            )
        }
        val q = SavedQueue(items, player.currentMediaItemIndex, player.currentPosition)
        prefs(this).edit().putString(QUEUE, Json.encodeToString(SavedQueue.serializer(), q)).apply()
    }

    private fun restoreQueue() {
        val text = prefs(this).getString(QUEUE, null) ?: return
        val q = try {
            Json.decodeFromString(SavedQueue.serializer(), text)
        } catch (e: Exception) {
            return
        }
        if (q.items.isEmpty()) return
        val items = q.items.map {
            item(it.id, android.net.Uri.parse(it.uri), it.title, it.artist, it.album, from = it.from)
        }
        player.setMediaItems(items, q.index.coerceIn(0, items.size - 1), q.position)
        player.prepare()
    }

    companion object {
        const val EQ = "app.trackdigger.EQ"
        const val EQ_ON = "eq_on"
        const val EQ_LEVELS = "eq_levels"
        const val EQ_FREQS = "eq_freqs"
        const val EQ_MIN = "eq_min"
        const val EQ_MAX = "eq_max"
        const val SLEEP = "app.trackdigger.SLEEP"
        const val MINUTES = "minutes"
        const val SLEEP_AT = "sleep_at"
        const val END_OF_SONG = -1L
        private const val QUEUE = "queue"

        fun prefs(context: Context) = context.getSharedPreferences("player", Context.MODE_PRIVATE)

        fun item(
            id: String,
            uri: android.net.Uri,
            title: String?,
            artist: String?,
            album: String?,
            genre: String? = null,
            from: String? = null,
        ) =
            MediaItem.Builder()
                .setMediaId(id)
                .setUri(uri)
                .setRequestMetadata(MediaItem.RequestMetadata.Builder().setMediaUri(uri).build())
                .setMediaMetadata(
                    MediaMetadata.Builder()
                        .setTitle(title)
                        .setArtist(artist)
                        .setAlbumTitle(album)
                        .setGenre(genre)
                        .setIsPlayable(true)
                        .setIsBrowsable(false)
                        .setExtras(from?.let { Bundle().apply { putString(CarryOn.FROM, it) } })
                        .build(),
                )
                .build()

        fun playable(item: MediaItem): MediaItem {
            val uri = item.localConfiguration?.uri ?: item.requestMetadata.mediaUri ?: return item
            return item.buildUpon().setUri(uri).build()
        }
    }
}
