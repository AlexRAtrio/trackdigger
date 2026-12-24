package app.trackdigger.player

import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.Timeline
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.ShuffleOrder.DefaultShuffleOrder

/**
 * Keeps the music going. When the last song of the queue starts, the songs of whatever comes
 * next (artist, album, genre or playlist, see [Library.after]) are added behind it, however the
 * queue was started: tapped, shuffled, asked for by voice or restored after a restart. A song
 * whose file can't be played is looked up again, and otherwise passed over.
 *
 * [next] and [find] read the library, so they run through [background] and answer on the
 * player's thread.
 */
@OptIn(UnstableApi::class)
class CarryOn(
    private val player: ExoPlayer,
    private val next: (from: String?, lastSong: String) -> List<MediaItem>,
    private val find: (song: String) -> MediaItem?,
    private val background: (work: () -> (() -> Unit)) -> Unit,
) : Player.Listener {
    private var asking = false
    private var failures = 0

    override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) = keepGoing()
    override fun onTimelineChanged(timeline: Timeline, reason: Int) = keepGoing()
    override fun onRepeatModeChanged(repeatMode: Int) = keepGoing()
    override fun onShuffleModeEnabledChanged(shuffleModeEnabled: Boolean) = keepGoing()

    override fun onPlaybackStateChanged(playbackState: Int) {
        if (playbackState == Player.STATE_READY) failures = 0
        keepGoing()
    }

    /** True when nothing is left to play after the current song. */
    private fun onLast(): Boolean =
        player.mediaItemCount > 0 && player.repeatMode == Player.REPEAT_MODE_OFF && !player.hasNextMediaItem()

    private fun keepGoing() {
        val last = player.currentMediaItem ?: return
        if (asking || !onLast()) return
        // Songs put in by hand ("Play next") say nothing about where the queue came from.
        val from = (player.currentMediaItemIndex downTo 0).firstNotNullOfOrNull { source(player.getMediaItemAt(it)) }
        asking = true
        background {
            val more = runCatching { next(from, last.mediaId) }.getOrDefault(emptyList())
            val answer = {
                asking = false
                val same = player.currentMediaItem?.mediaId == last.mediaId
                if (!same) keepGoing() else if (more.isNotEmpty() && onLast()) add(more)
            }
            answer
        }
    }

    private fun add(more: List<MediaItem>) {
        val ended = player.playbackState == Player.STATE_ENDED
        val count = player.mediaItemCount
        if (player.shuffleModeEnabled) {
            // By default new songs land anywhere in the shuffle, also before the current one,
            // where they would never be heard. Put them all behind it.
            val order = mutableListOf<Int>()
            val timeline = player.currentTimeline
            var i = timeline.getFirstWindowIndex(true)
            while (i != C.INDEX_UNSET) {
                order.add(i)
                i = timeline.getNextWindowIndex(i, Player.REPEAT_MODE_OFF, true)
            }
            order += (count until count + more.size).shuffled()
            player.addMediaItems(more)
            player.setShuffleOrder(DefaultShuffleOrder(order.toIntArray(), System.nanoTime()))
        } else {
            player.addMediaItems(more)
        }
        if (ended) player.seekToNextMediaItem() // the library took longer to read than the song
    }

    /** One missing or broken file must not stop the music. */
    override fun onPlayerError(error: PlaybackException) {
        val broken = player.currentMediaItem ?: return
        background {
            val found = runCatching { find(broken.mediaId) }.getOrNull()
            val answer = {
                if (player.currentMediaItem?.mediaId == broken.mediaId && player.playerError != null) {
                    recover(broken, found)
                }
            }
            answer
        }
    }

    private fun recover(broken: MediaItem, found: MediaItem?) {
        if (found != null && file(found) != file(broken)) { // TrackDigger moved it meanwhile
            val moved = found.buildUpon().setMediaMetadata(
                found.mediaMetadata.buildUpon().setExtras(broken.mediaMetadata.extras).build(),
            ).build()
            player.replaceMediaItem(player.currentMediaItemIndex, moved)
        } else {
            // Everything failing in a row means the folder itself can't be read: stop trying.
            if (++failures > MAX_FAILURES || !player.hasNextMediaItem()) return
            player.seekToNextMediaItem()
        }
        player.prepare()
    }

    private fun file(item: MediaItem) = item.localConfiguration?.uri ?: item.requestMetadata.mediaUri

    companion object {
        const val FROM = "from"
        private const val MAX_FAILURES = 30

        /** Where in the library a queued song was started from, e.g. "artist:Norah Jones". */
        fun source(item: MediaItem): String? = item.mediaMetadata.extras?.getString(FROM)
    }
}
