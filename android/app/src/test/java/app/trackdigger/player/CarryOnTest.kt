package app.trackdigger.player

import android.content.Context
import android.net.Uri
import android.os.Handler
import android.os.Looper
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.MediaSource
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import androidx.media3.test.utils.FakeMediaSourceFactory
import androidx.media3.test.utils.TestExoPlayerBuilder
import androidx.media3.test.utils.robolectric.RobolectricUtil.runMainLooperUntil
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/** Plays real queues to their end in ExoPlayer and looks at what is heard next. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class CarryOnTest {
    private fun song(id: String, artist: String, album: String? = null, year: Int? = null, genre: String = "Pop") =
        Song(id, "$id.mp3", id, artist, album = album, year = year, genre = genre)

    private val songs = listOf(
        song("a1", "Anna"), song("a2", "Anna"),
        song("b1", "Bob", "First", 2001), song("b2", "Bob", "First", 2001),
        song("b3", "Bob", "Second", 2005), song("b4", "Bob", "Second", 2005),
        song("b5", "Bob", genre = "Jazz"),
        song("c1", "Cleo", genre = "Jazz"),
    )
    private val library = Library(
        LibraryIndex(
            songs = songs,
            playlists = listOf(
                IndexPlaylist("p1", "One", listOf("a1")),
                IndexPlaylist("p2", "Empty"),
                IndexPlaylist("p3", "Three", listOf("c1")),
            ),
        ),
        Uri.parse("content://com.android.externalstorage.documents/tree/primary%3AMusic"),
    )

    private val heard = mutableListOf<String>()
    private lateinit var player: ExoPlayer
    /** Songs whose file is gone, and songs that TrackDigger has filed elsewhere since. */
    private val missing = mutableSetOf<String>()
    private val moved = mutableSetOf<String>()

    private fun item(id: String, from: String?, file: String = "file:///music/$id.mp3") =
        PlaybackService.item(id, Uri.parse(if (id in missing) "file:///missing/$id.mp3" else file), id, "x", null, from = from)

    @Before fun setUp() {
        val context: Context = RuntimeEnvironment.getApplication()
        val files = ProgressiveMediaSource.Factory(DefaultDataSource.Factory(context))
        val fake = FakeMediaSourceFactory()
        player = TestExoPlayerBuilder(context).setMediaSourceFactory(
            object : MediaSource.Factory by fake {
                override fun createMediaSource(mediaItem: MediaItem): MediaSource =
                    if ("/missing/" in mediaItem.localConfiguration!!.uri.toString()) files.createMediaSource(mediaItem)
                    else fake.createMediaSource(mediaItem)
            },
        ).build()
        val main = Handler(Looper.getMainLooper())
        player.addListener(
            CarryOn(
                player,
                next = { from, last ->
                    library.after(from, last)?.let { (source, s) -> s.map { item(it.id, source) } } ?: emptyList()
                },
                find = { id -> if (id in moved) item(id, null, "file:///moved/$id.mp3").let {
                    it.buildUpon().setUri("file:///moved/$id.mp3").build()
                } else item(id, null) },
                background = { work -> main.post { val answer = work(); main.post { answer() } } },
            ),
        )
        player.addListener(object : Player.Listener {
            override fun onIsPlayingChanged(isPlaying: Boolean) = note()
            override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) = note()
            private fun note() {
                val id = player.currentMediaItem?.mediaId ?: return
                if (player.isPlaying && heard.lastOrNull() != id) heard.add(id)
            }
        })
    }

    @After fun tearDown() = player.release()

    private fun play(ids: List<String>, from: String?, shuffled: Boolean = false) {
        player.shuffleModeEnabled = shuffled
        player.setMediaItems(ids.map { item(it, from) })
        player.prepare()
        player.play()
    }

    private fun listenUntil(count: Int): List<String> {
        runMainLooperUntil { heard.size >= count }
        return heard.take(count)
    }

    @Test fun anArtistCarriesOnWithTheNextArtist() {
        play(listOf("a1", "a2"), "artist:Anna")
        assertEquals(listOf("a1", "a2", "b1", "b2", "b3", "b4", "b5", "c1", "a1"), listenUntil(9))
    }

    @Test fun anAlbumCarriesOnWithTheNextAlbumThenLooseSongsThenTheNextArtist() {
        play(listOf("b1", "b2"), "album:Bob\u0000First")
        assertEquals(listOf("b1", "b2", "b3", "b4", "b5", "c1"), listenUntil(6))
    }

    @Test fun aShuffledArtistPlaysEverySongOnceAndThenTheWholeNextArtist() {
        play(listOf("a1", "a2"), "artist:Anna", shuffled = true)
        runMainLooperUntil { heard.size >= 7 }
        // two songs of Anna are not always both heard: shuffle may start on either one
        val bob = heard.filter { it.startsWith("b") }
        assertEquals(setOf("b1", "b2", "b3", "b4", "b5"), bob.toSet())
        assertEquals(5, bob.size)
    }

    @Test fun genresAndPlaylistsCarryOnWithTheNextOne() {
        assertEquals("genre:Jazz", library.after("genre:Pop", "b4")?.first)
        assertEquals("genre:Pop", library.after("genre:Jazz", "c1")?.first)
        assertEquals("playlist:p3", library.after("playlist:p1", "a1")?.first) // not the empty one
        val own = listOf(
            OwnPlaylist("1", "x", listOf(PlaylistEntry("song", "a1"))),
            OwnPlaylist("2", "y", listOf(PlaylistEntry("artist", "Cleo"))),
        )
        assertEquals("own:2" to listOf("c1"), library.after("own:1", "a1", own)?.let { (f, s) -> f to s.map { it.id } })
        assertEquals("artist:Bob", library.after(null, "a1")?.first) // search results, voice
        assertEquals("artist:Bob", library.after("own:deleted", "a1")?.first)
        assertNull(library.after(null, "gone"))
    }

    @Test fun variousAndUnknownArtistsAreOneEntryOnTop() {
        val mixed = Library(
            LibraryIndex(
                songs = listOf(
                    song("1", "10cc"), song("2", "Abba"), song("3", "Unknown Artist"),
                    song("4", "Beck", "Rock Mix").copy(albumArtist = "Various Artists"),
                ),
            ),
            Uri.parse("content://com.android.externalstorage.documents/tree/primary%3AMusic"),
        )
        assertEquals(listOf("_Various Artists", "10cc", "Abba"), mixed.artists.map { it.name })
        assertEquals(listOf("4", "3"), mixed.artists.first().allSongs.map { it.id })
        // playlists made with the old names still find their songs
        assertEquals("Rock Mix", mixed.album("Various Artists\u0000Rock Mix")?.name)
        assertEquals("_Various Artists", mixed.artist("Unknown Artist")?.name)
        assertEquals("Unknown Artist", mixed.byId["3"]?.artistName)
    }

    @Test fun repeatStaysWithTheSameSongs() {
        player.repeatMode = Player.REPEAT_MODE_ALL
        play(listOf("a1", "a2"), "artist:Anna")
        assertEquals(listOf("a1", "a2", "a1", "a2", "a1"), listenUntil(5))
        assertEquals(2, player.mediaItemCount)
    }

    @Test fun aMissingFileIsPassedOver() {
        missing += "a2"
        play(listOf("a1", "a2"), "artist:Anna")
        assertEquals(listOf("a1", "b1", "b2"), listenUntil(3))
    }

    @Test fun aFileThatWasMovedIsFoundAgain() {
        missing += "a2"
        moved += "a2"
        play(listOf("a1", "a2"), "artist:Anna")
        assertEquals(listOf("a1", "a2", "b1"), listenUntil(3))
    }
}
