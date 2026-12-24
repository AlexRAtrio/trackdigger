package app.trackdigger.player

import android.content.ComponentName
import android.content.Context
import android.os.Bundle
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.session.MediaController
import androidx.media3.session.SessionCommand
import androidx.media3.session.SessionToken
import com.google.common.util.concurrent.MoreExecutors

/** The app's side of the player: commands go to PlaybackService, state comes back for the UI. */
class PlayerConnection(private val context: Context) {
    private var controller: MediaController? = null

    var current by mutableStateOf<MediaItem?>(null); private set
    var isPlaying by mutableStateOf(false); private set
    var duration by mutableLongStateOf(0L); private set
    var position by mutableLongStateOf(0L); private set
    var shuffle by mutableStateOf(false); private set
    var repeat by mutableStateOf(Player.REPEAT_MODE_OFF); private set
    var queue by mutableStateOf<List<MediaItem>>(emptyList()); private set
    var queueIndex by mutableStateOf(0); private set
    var sleepAt by mutableLongStateOf(0L); private set

    fun connect() {
        if (controller != null) return
        val token = SessionToken(context, ComponentName(context, PlaybackService::class.java))
        val future = MediaController.Builder(context, token).buildAsync()
        future.addListener({
            val c = future.get()
            controller = c
            c.addListener(object : Player.Listener {
                override fun onEvents(player: Player, events: Player.Events) = refresh()
            })
            refresh()
        }, MoreExecutors.directExecutor())
    }

    fun release() {
        controller?.release()
        controller = null
    }

    /** Called often by the UI to move the progress bar. */
    fun tick() {
        val c = controller ?: return
        position = c.currentPosition
        duration = c.duration.coerceAtLeast(0L)
        sleepAt = PlaybackService.prefs(context).getLong(PlaybackService.SLEEP_AT, 0L)
    }

    private fun refresh() {
        val c = controller ?: return
        current = c.currentMediaItem
        isPlaying = c.isPlaying
        shuffle = c.shuffleModeEnabled
        repeat = c.repeatMode
        queue = (0 until c.mediaItemCount).map { c.getMediaItemAt(it) }
        queueIndex = c.currentMediaItemIndex
        tick()
    }

    fun play(library: Library, songs: List<Song>, start: Int = 0, shuffled: Boolean = false, from: String? = null) {
        val c = controller ?: return
        if (songs.isEmpty()) return
        val items = songs.map {
            PlaybackService.item(it.id, library.uri(it), it.title, it.artistName, it.album, it.genre, from)
        }
        c.shuffleModeEnabled = shuffled
        val first = if (shuffled) items.indices.random() else start
        c.setMediaItems(items, first, 0L)
        c.prepare()
        c.play()
    }

    /** A spoken or typed request; PlaybackService decides what it means. */
    fun playSearch(query: String) {
        val c = controller ?: return
        val item = MediaItem.Builder()
            .setRequestMetadata(MediaItem.RequestMetadata.Builder().setSearchQuery(query).build())
            .build()
        c.shuffleModeEnabled = false
        c.setMediaItem(item)
        c.prepare()
        c.play()
    }

    val connected: Boolean get() = controller != null

    fun playNext(library: Library, songs: List<Song>) {
        val c = controller ?: return
        val items = songs.map {
            PlaybackService.item(it.id, library.uri(it), it.title, it.artistName, it.album, it.genre)
        }
        if (c.mediaItemCount == 0) return play(library, songs)
        c.addMediaItems(c.currentMediaItemIndex + 1, items)
    }

    fun addToQueue(library: Library, songs: List<Song>) {
        val c = controller ?: return
        if (c.mediaItemCount == 0) return play(library, songs)
        c.addMediaItems(songs.map {
            PlaybackService.item(it.id, library.uri(it), it.title, it.artistName, it.album, it.genre)
        })
    }

    fun toggle() = controller?.run { if (isPlaying) pause() else { if (playbackState == Player.STATE_IDLE) prepare(); play() } }
    fun next() = controller?.seekToNextMediaItem()
    fun previous() = controller?.seekToPrevious()
    fun seek(ms: Long) = controller?.seekTo(ms)
    fun jump(index: Int) = controller?.seekToDefaultPosition(index)
    fun remove(index: Int) = controller?.removeMediaItem(index)
    fun move(from: Int, to: Int) = controller?.moveMediaItem(from, to)
    fun toggleShuffle() = controller?.run { shuffleModeEnabled = !shuffleModeEnabled }
    fun cycleRepeat() = controller?.run {
        repeatMode = when (repeatMode) {
            Player.REPEAT_MODE_OFF -> Player.REPEAT_MODE_ALL
            Player.REPEAT_MODE_ALL -> Player.REPEAT_MODE_ONE
            else -> Player.REPEAT_MODE_OFF
        }
    }

    /** minutes > 0: pause after that long; 0: at the end of this song; -1: cancel. */
    fun sleep(minutes: Int) {
        val c = controller ?: return
        val args = Bundle().apply { putInt(PlaybackService.MINUTES, minutes) }
        c.sendCustomCommand(SessionCommand(PlaybackService.SLEEP, Bundle.EMPTY), args)
    }

    /** Equaliser: levels in millibels, one per band, plus on/off. */
    fun setEqualizer(enabled: Boolean, levels: IntArray) {
        val c = controller ?: return
        val args = Bundle().apply {
            putBoolean(PlaybackService.EQ_ON, enabled)
            putIntArray(PlaybackService.EQ_LEVELS, levels)
        }
        c.sendCustomCommand(SessionCommand(PlaybackService.EQ, Bundle.EMPTY), args)
        val p = PlaybackService.prefs(context).edit()
        p.putBoolean(PlaybackService.EQ_ON, enabled)
        p.putString(PlaybackService.EQ_LEVELS, levels.joinToString(","))
        p.apply()
    }
}
