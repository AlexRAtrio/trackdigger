package app.trackdigger.player

import android.content.Context
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.io.File
import java.util.UUID

/**
 * One step of a playlist: a song, an album, an artist or a genre. A playlist is just these
 * steps in your order, so the same song can sit in as many playlists as you like.
 */
@Serializable
data class PlaylistEntry(val kind: String, val ref: String)

@Serializable
data class OwnPlaylist(
    val id: String = UUID.randomUUID().toString(),
    val name: String,
    val entries: List<PlaylistEntry> = emptyList(),
)

@Serializable
private data class Saved(val playlists: List<OwnPlaylist> = emptyList())

/** Your own playlists, kept in the app's storage on the phone. */
const val FAVOURITES = "favourites"

class PlaylistStore(context: Context) {
    private val file = File(context.filesDir, "playlists.json")
    private val json = Json { ignoreUnknownKeys = true; prettyPrint = true }

    var all by mutableStateOf(load()); private set

    private fun load(): List<OwnPlaylist> = try {
        json.decodeFromString(Saved.serializer(), file.readText()).playlists
    } catch (e: Exception) {
        emptyList()
    }

    private fun save(list: List<OwnPlaylist>) {
        all = list
        val tmp = File(file.parentFile, "playlists.json.tmp")
        tmp.writeText(json.encodeToString(Saved.serializer(), Saved(list)))
        tmp.renameTo(file)
    }

    fun isFavourite(songId: String): Boolean =
        get(FAVOURITES)?.entries?.any { it.kind == "song" && it.ref == songId } == true

    /** The heart: adds the song to the Favourites playlist (made on first use), or removes it. */
    fun toggleFavourite(songId: String) {
        if (get(FAVOURITES) == null) save(listOf(OwnPlaylist(FAVOURITES, "Favourites")) + all)
        update(FAVOURITES) { p ->
            val has = p.entries.any { it.kind == "song" && it.ref == songId }
            p.copy(
                entries = if (has) p.entries.filterNot { it.kind == "song" && it.ref == songId }
                else p.entries + PlaylistEntry("song", songId),
            )
        }
    }

    fun get(id: String): OwnPlaylist? = all.firstOrNull { it.id == id }

    fun create(name: String, first: List<PlaylistEntry> = emptyList()): OwnPlaylist {
        val p = OwnPlaylist(name = name.trim().ifEmpty { "New playlist" }, entries = first)
        save(all + p)
        return p
    }

    fun add(id: String, entries: List<PlaylistEntry>) = update(id) { it.copy(entries = it.entries + entries) }
    fun rename(id: String, name: String) = update(id) { it.copy(name = name.trim().ifEmpty { it.name }) }
    fun delete(id: String) = save(all.filterNot { it.id == id })

    fun removeAt(id: String, index: Int) = update(id) {
        it.copy(entries = it.entries.filterIndexed { i, _ -> i != index })
    }

    fun move(id: String, from: Int, to: Int) = update(id) {
        if (to !in it.entries.indices || from !in it.entries.indices) return@update it
        val list = it.entries.toMutableList()
        list.add(to, list.removeAt(from))
        it.copy(entries = list)
    }

    private fun update(id: String, change: (OwnPlaylist) -> OwnPlaylist) =
        save(all.map { if (it.id == id) change(it) else it })
}
