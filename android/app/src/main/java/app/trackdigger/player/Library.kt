package app.trackdigger.player

import android.content.Context
import android.net.Uri
import android.provider.DocumentsContract
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

/** One song, as TrackDigger describes it in .trackdigger-library.json. */
@Serializable
data class Song(
    val id: String,
    val path: String,
    val title: String,
    val artist: String? = null,
    val album: String? = null,
    @SerialName("album_artist") val albumArtist: String? = null,
    val year: Int? = null,
    val track: Int? = null,
    val genre: String? = null,
    val duration: Double? = null,
    val added: String? = null,
) {
    val artistName: String get() = artist ?: "Unknown Artist"
    /** The artist it is listed under. */
    val group: String get() = listed(albumArtist ?: artist)
}

/**
 * Mixes, compilations and songs by nobody known are one entry in the list of artists, always on
 * top. (The Library page on the computer does the same.)
 */
const val VARIOUS = "_Various Artists"

private fun listed(name: String?): String = when (name?.trim()?.lowercase()) {
    null, "", "various artists", "unknown artist" -> VARIOUS
    else -> name.orEmpty()
}

@Serializable
data class IndexPlaylist(val id: String, val title: String, val songs: List<String> = emptyList())

@Serializable
data class LibraryIndex(
    val format: Int = 1,
    val songs: List<Song> = emptyList(),
    val playlists: List<IndexPlaylist> = emptyList(),
    @SerialName("artist_images") val artistImages: Map<String, String> = emptyMap(),
    @SerialName("report_url") val reportUrl: String? = null,
)

data class Album(val artist: String, val name: String, val year: Int?, val songs: List<Song>) {
    val key: String get() = "$artist\u0000$name"
}

data class ArtistEntry(val name: String, val albums: List<Album>, val loose: List<Song>) {
    val count: Int get() = albums.sumOf { it.songs.size } + loose.size
    val allSongs: List<Song> get() = albums.flatMap { it.songs } + loose
}

/** The library in memory, with the groupings the screens need. */
class Library(val index: LibraryIndex, private val tree: Uri) {
    val songs: List<Song> = index.songs
    val byId: Map<String, Song> = songs.associateBy { it.id }

    val albums: List<Album> = songs.filter { it.album != null }
        .groupBy { it.group to it.album!! }
        .map { (k, s) ->
            Album(k.first, k.second, s.mapNotNull { it.year }.maxOrNull(), s.sortedWith(trackOrder))
        }
        .sortedWith(compareBy({ it.name.lowercase() }, { it.artist.lowercase() }))

    val artists: List<ArtistEntry> = songs.groupBy { it.group }
        .map { (name, s) ->
            val albums = this.albums.filter { it.artist == name }
                .sortedWith(compareBy({ it.year ?: 9999 }, { it.name.lowercase() }))
            ArtistEntry(name, albums, s.filter { it.album == null }.sortedBy { it.title.lowercase() })
        }
        .sortedWith(compareBy({ it.name != VARIOUS }, { it.name.lowercase() }))

    val genres: List<Pair<String, List<Song>>> = songs.groupBy { it.genre ?: "Other" }
        .toList()
        .sortedByDescending { it.second.size }

    val playlists: List<Pair<IndexPlaylist, List<Song>>> =
        index.playlists.map { p -> p to p.songs.mapNotNull { byId[it] } }

    fun artist(name: String): ArtistEntry? = listed(name).let { n -> artists.firstOrNull { it.name == n } }

    /** Playlists made before may still say "Various Artists". */
    fun album(key: String): Album? {
        val k = listed(key.substringBefore('\u0000')) + "\u0000" + key.substringAfter('\u0000')
        return albums.firstOrNull { it.key == k }
    }

    fun search(query: String, limit: Int = 200): List<Song> {
        val words = query.lowercase().split(' ').filter { it.isNotBlank() }
        if (words.isEmpty()) return emptyList()
        return songs.asSequence()
            .filter { s ->
                val hay = listOfNotNull(s.title, s.artist, s.album, s.albumArtist, s.genre)
                    .joinToString(" ").lowercase()
                words.all { it in hay }
            }
            .take(limit)
            .toList()
    }

    /** The file of a song, inside the folder the user picked. */
    fun uri(song: Song): Uri = songUri(tree, song.path)

    /** The artist's picture TrackDigger saved, if there is one. */
    fun artistImage(name: String): Uri? = index.artistImages[name]?.let { songUri(tree, it) }

    fun genreSongs(name: String): List<Song> = genres.firstOrNull { it.first == name }?.second ?: emptyList()

    /**
     * What to play for a spoken or typed request ("Norah Jones", "Feels Like Home", "jazz",
     * "ita"): an artist, album, playlist or genre with that name, else the songs that match.
     * An empty request plays everything, shuffled.
     */
    fun resolve(query: String, own: List<OwnPlaylist> = emptyList()): List<Song> {
        val q = query.trim().lowercase()
        if (q.isEmpty()) return songs.shuffled()
        fun same(a: String?) = a != null && a.trim().lowercase() == q
        artists.firstOrNull { same(it.name) }?.let { return it.allSongs }
        own.firstOrNull { same(it.name) }?.let { return expand(it) }
        playlists.firstOrNull { same(it.first.title) }?.let { return it.second }
        albums.firstOrNull { same(it.name) }?.let { return it.songs }
        genres.firstOrNull { same(it.first) }?.let { return it.second.shuffled() }
        artists.firstOrNull { it.name.lowercase().contains(q) }?.let { return it.allSongs }
        songs.filter { same(it.title) }.takeIf { it.isNotEmpty() }?.let { return it }
        return search(query)
    }

    /**
     * What plays when the songs of [from] have ended, with where those come from: the artist's
     * next album, then their other songs, then the next artist; the next genre; the next
     * playlist. After the last one it starts again at the first. Without a [from] (search
     * results, a request by voice) it is the artist after [lastSong]'s.
     */
    fun after(from: String?, lastSong: String, own: List<OwnPlaylist> = emptyList()): Pair<String, List<Song>>? {
        val kind = from?.substringBefore(':')
        val ref = from?.substringAfter(':') ?: ""
        fun <T> following(list: List<T>, kind: String, id: (T) -> String, songs: (T) -> List<Song>): Pair<String, List<Song>>? {
            val i = list.indexOfFirst { id(it) == ref }
            if (i < 0) return null
            val next = (list.drop(i + 1) + list.take(i)).firstOrNull { songs(it).isNotEmpty() } ?: return null
            return "$kind:${id(next)}" to songs(next)
        }
        fun nextArtist(name: String?): Pair<String, List<Song>>? {
            val i = artists.indexOfFirst { it.name == name }
            if (i < 0 || artists.size < 2) return null
            val a = artists[(i + 1) % artists.size]
            return "artist:${a.name}" to a.allSongs
        }
        val next = when (kind) {
            "genre" -> following(genres, kind, { it.first }, { it.second })
            "playlist" -> following(playlists, kind, { it.first.id }, { it.second })
            "own" -> following(own, kind, { it.id }, { expand(it) })
            "artist" -> nextArtist(ref)
            "album" -> album(ref)?.let { al ->
                val a = artist(al.artist)
                val later = a?.albums?.let { it.getOrNull(it.indexOfFirst { x -> x.key == al.key } + 1) }
                when {
                    later != null -> "album:${later.key}" to later.songs
                    a != null && a.loose.isNotEmpty() -> "artist:${a.name}" to a.loose
                    else -> nextArtist(al.artist)
                }
            }
            else -> null
        }
        return next ?: nextArtist(byId[lastSong]?.group)
    }

    /** A playlist of your own, as songs, in its order. */
    fun expand(p: OwnPlaylist): List<Song> = p.entries.flatMap { e ->
        when (e.kind) {
            "song" -> listOfNotNull(byId[e.ref])
            "album" -> album(e.ref)?.songs ?: emptyList()
            "artist" -> artist(e.ref)?.allSongs ?: emptyList()
            "genre" -> genreSongs(e.ref)
            else -> emptyList()
        }
    }

    fun describe(e: PlaylistEntry): Pair<String, String> = when (e.kind) {
        "song" -> byId[e.ref]?.let { it.title to "Song · ${it.artistName}" } ?: (e.ref to "Song (gone)")
        "album" -> album(e.ref)?.let { it.name to "Album · ${it.artist} · ${it.songs.size} songs" }
            ?: (e.ref.substringAfter('\u0000') to "Album (gone)")
        "artist" -> artist(e.ref)?.let { it.name to "Artist · ${it.count} songs" } ?: (e.ref to "Artist (gone)")
        "genre" -> e.ref to "Genre · ${genreSongs(e.ref).size} songs"
        else -> e.ref to e.kind
    }

    companion object {
        const val INDEX_NAME = ".trackdigger-library.json"
        private val json = Json { ignoreUnknownKeys = true; coerceInputValues = true }

        val trackOrder: Comparator<Song> =
            compareBy<Song>({ it.track ?: 9999 }, { it.title.lowercase() })

        fun songUri(tree: Uri, path: String): Uri {
            val root = DocumentsContract.getTreeDocumentId(tree)
            return DocumentsContract.buildDocumentUriUsingTree(tree, "$root/$path")
        }

        /** Reads the index TrackDigger writes into the library folder. Null if it isn't there. */
        fun load(context: Context, tree: Uri): Library? {
            val uri = songUri(tree, INDEX_NAME)
            val text = try {
                context.contentResolver.openInputStream(uri)?.use { it.readBytes().decodeToString() }
            } catch (e: Exception) {
                null
            } ?: return null
            return Library(json.decodeFromString(LibraryIndex.serializer(), text), tree)
        }

        /** When the index last changed, to reload it after Syncthing brings a new one. */
        fun indexStamp(context: Context, tree: Uri): Long {
            val uri = songUri(tree, INDEX_NAME)
            return try {
                context.contentResolver.query(
                    uri, arrayOf(DocumentsContract.Document.COLUMN_LAST_MODIFIED), null, null, null,
                )?.use { c -> if (c.moveToFirst()) c.getLong(0) else 0L } ?: 0L
            } catch (e: Exception) {
                0L
            }
        }
    }
}
