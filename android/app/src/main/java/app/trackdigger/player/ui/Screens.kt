package app.trackdigger.player.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Add
import androidx.compose.material.icons.rounded.Search
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.trackdigger.player.Album
import app.trackdigger.player.Library
import app.trackdigger.player.PlaylistEntry
import app.trackdigger.player.PlaylistStore
import app.trackdigger.player.Song

/** Everything a list screen needs to start music and move around. */
class Nav(
    val library: Library,
    /** songs, which one first, shuffled?, and where they are from ("artist:Norah Jones"), so
     *  that the player knows what comes after them (see Library.after). */
    val play: (List<Song>, Int, Boolean, String?) -> Unit,
    val actions: SongActions,
    val openArtist: (String) -> Unit,
    val openAlbum: (String) -> Unit,
    val openGenre: (String) -> Unit,
    val openPlaylist: (String) -> Unit,
    val playingId: String?,
    val store: PlaylistStore,
    val addTo: (List<PlaylistEntry>) -> Unit,
    val openOwn: (String) -> Unit,
    val newPlaylist: () -> Unit,
)

@Composable
fun SongList(
    nav: Nav,
    songs: List<Song>,
    header: @Composable () -> Unit = {},
    numbered: Boolean = false,
    /** What these songs are ("album:..."), for the player to carry on after them. */
    from: String? = null,
    /** Play from song i of a longer list than the one shown. */
    playFrom: ((Int) -> Unit)? = null,
) {
    LazyColumn(Modifier.fillMaxSize(), contentPadding = listPadding) {
        item { header() }
        itemsIndexed(songs, key = { i, s -> "$i:${s.id}" }) { i, s ->
            SongRow(
                nav.library, s, onClick = { if (playFrom != null) playFrom(i) else nav.play(songs, i, false, from) }, actions = nav.actions,
                showCover = !numbered, number = if (numbered) (s.track ?: (i + 1)) else null,
                playing = s.id == nav.playingId,
            )
        }
    }
}

@Composable
fun ArtistsTab(nav: Nav) {
    LazyColumn(Modifier.fillMaxSize(), contentPadding = listPadding) {
        items(nav.library.artists, key = { it.name }) { a ->
            val first = a.allSongs.firstOrNull()
            ListRow(
                a.name, "${a.count} songs" + if (a.albums.isNotEmpty()) " · ${a.albums.size} albums" else "",
                leading = {
                    val pic = nav.library.artistImage(a.name)
                    if (pic != null) Cover("artist:" + a.name, pic, 48.dp, px = 128, round = true)
                    else Cover(
                        a.name + "\u0000" + (first?.album ?: first?.id), first?.let { nav.library.uri(it) },
                        48.dp, px = 128, label = a.name,
                    )
                },
                onClick = { nav.openArtist(a.name) },
            )
        }
    }
}

@Composable
fun AlbumGrid(nav: Nav, albums: List<Album>, header: @Composable () -> Unit = {}) {
    LazyVerticalGrid(
        GridCells.Adaptive(150.dp), Modifier.fillMaxSize(),
        contentPadding = PaddingValues(12.dp), horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        item(span = { androidx.compose.foundation.lazy.grid.GridItemSpan(maxLineSpan) }) { header() }
        items(albums, key = { it.key }) { al ->
            Column(Modifier.clickable { nav.openAlbum(al.key) }) {
                Cover(al.key, nav.library.uri(al.songs.first()), 150.dp, radius = 14.dp, px = 384)
                Text(al.name, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyMedium)
                Text(
                    listOfNotNull(al.artist, al.year?.toString()).joinToString(" · "),
                    maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall,
                )
            }
        }
    }
}

@Composable
fun GenresTab(nav: Nav) {
    LazyColumn(Modifier.fillMaxSize(), contentPadding = listPadding) {
        items(nav.library.genres, key = { it.first }) { (genre, songs) ->
            ListRow(genre, "${songs.size} songs", leading = {
                val s = songs.first()
                Cover(s.group + "\u0000" + (s.album ?: s.id), nav.library.uri(s), 48.dp, px = 128)
            }, onClick = { nav.openGenre(genre) })
        }
    }
}

@Composable
fun PlaylistsTab(nav: Nav) {
    LazyColumn(Modifier.fillMaxSize(), contentPadding = listPadding) {
        item {
            Row(Modifier.fillMaxWidth().padding(end = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                SectionTitle("Your playlists")
                Spacer(Modifier.weight(1f))
                GradientButton("New", Icons.Rounded.Add, nav.newPlaylist)
            }
        }
        items(nav.store.all, key = { "own:" + it.id }) { p ->
            val songs = nav.library.expand(p)
            ListRow(p.name, "${p.entries.size} steps · ${songs.size} songs", leading = {
                val s = songs.firstOrNull()
                Cover("own:" + p.id, s?.let { nav.library.uri(it) }, 48.dp, px = 128)
            }, onClick = { nav.openOwn(p.id) })
        }
        if (nav.store.all.isEmpty()) {
            item {
                Text(
                    "Make one with New, or long-press a song (or use the + next to Play on an album, artist or genre).",
                    Modifier.padding(horizontal = 16.dp, vertical = 6.dp), style = MaterialTheme.typography.bodySmall,
                )
            }
        }
        item { SectionTitle("From your YouTube playlists") }
        items(nav.library.playlists, key = { it.first.id }) { (p, songs) ->
            ListRow(p.title, "${songs.size} songs", leading = {
                val s = songs.firstOrNull()
                Cover(p.id, s?.let { nav.library.uri(it) }, 48.dp, px = 128)
            }, onClick = { nav.openPlaylist(p.id) })
        }
    }
}

@Composable
fun SearchTab(nav: Nav) {
    var query by rememberSaveable { mutableStateOf("") }
    val results = remember(query) { nav.library.search(query) }
    val artists = remember(query) {
        if (query.isBlank()) emptyList()
        else nav.library.artists.filter { it.name.contains(query.trim(), ignoreCase = true) }.take(8)
    }
    Column(Modifier.fillMaxSize()) {
        OutlinedTextField(
            query, { query = it }, Modifier.fillMaxWidth().padding(12.dp),
            placeholder = { Text("Artist, album, title or genre") },
            leadingIcon = { Icon(Icons.Rounded.Search, null) },
            singleLine = true, textStyle = MaterialTheme.typography.bodyLarge,
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
            colors = OutlinedTextFieldDefaults.colors(
                focusedBorderColor = TD.pink, unfocusedBorderColor = TD.line, cursorColor = TD.pink,
            ),
        )
        SongList(nav, results, header = {
            Column {
                artists.forEach { a ->
                    ListRow(a.name, "Artist · ${a.count} songs", leading = {}, onClick = { nav.openArtist(a.name) })
                }
                if (artists.isNotEmpty() && results.isNotEmpty()) SectionTitle("Songs")
            }
        })
    }
}

@Composable
fun ArtistScreen(nav: Nav, name: String) {
    val a = nav.library.artist(name) ?: return
    var sortBy by rememberSaveable(a.name) { mutableStateOf("name") }
    val loose = remember(a.name, sortBy) {
        when (sortBy) {
            "duration" -> a.loose.sortedByDescending { it.duration ?: 0.0 }
            "added" -> a.loose.sortedByDescending { it.added ?: "" }
            else -> a.loose.sortedBy { it.title.lowercase() }
        }
    }
    val albumSongs = remember(a.name) { a.albums.flatMap { it.songs } }
    val queue = remember(a.name, sortBy) { albumSongs + loose }
    val offset = albumSongs.size
    SongList(nav, loose, playFrom = { i -> nav.play(queue, offset + i, false, "artist:$name") }, header = {
        Column(Modifier.padding(horizontal = 16.dp)) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.Center) {
                Cover("artist:" + a.name, nav.library.artistImage(a.name), 200.dp, px = 600, round = true, label = a.name)
            }
            Spacer(Modifier.height(10.dp))
            Text(a.name, style = MaterialTheme.typography.headlineMedium)
            Text("${a.count} songs", style = MaterialTheme.typography.bodySmall)
            PlayShuffle(
                { nav.play(queue, 0, false, "artist:$name") }, { nav.play(a.allSongs, 0, true, "artist:$name") },
                { nav.addTo(listOf(PlaylistEntry("artist", a.name))) },
            )
            a.albums.forEach { al ->
                Row(
                    Modifier.fillMaxWidth().clickable { nav.openAlbum(al.key) }.padding(vertical = 6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Cover(al.key, nav.library.uri(al.songs.first()), 64.dp, px = 192)
                    Spacer(Modifier.width(12.dp))
                    Column {
                        Text(al.name, style = MaterialTheme.typography.bodyLarge, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Text(
                            listOfNotNull(al.year?.toString(), "${al.songs.size} songs").joinToString(" · "),
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                }
            }
            if (a.loose.isNotEmpty()) {
                SectionTitle("Songs")
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    listOf("name" to "Name", "duration" to "Longest", "added" to "Newest").forEach { (k, label) ->
                        androidx.compose.material3.FilterChip(
                            selected = sortBy == k, onClick = { sortBy = k }, label = { Text(label) },
                        )
                    }
                }
            }
        }
    })
}

@Composable
fun AlbumScreen(nav: Nav, key: String) {
    val al = nav.library.album(key) ?: return
    SongList(nav, al.songs, numbered = true, from = "album:$key", header = {
        Column(Modifier.fillMaxWidth().padding(16.dp), horizontalAlignment = Alignment.CenterHorizontally) {
            Cover(al.key, nav.library.uri(al.songs.first()), 240.dp, radius = 18.dp, px = 720)
            Spacer(Modifier.height(10.dp))
            Text(al.name, style = MaterialTheme.typography.titleLarge)
            Text(
                listOfNotNull(al.artist, al.year?.toString(), "${al.songs.size} songs").joinToString(" · "),
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.clickable { nav.openArtist(al.artist) },
            )
            PlayShuffle(
                { nav.play(al.songs, 0, false, "album:$key") }, { nav.play(al.songs, 0, true, "album:$key") },
                { nav.addTo(listOf(PlaylistEntry("album", al.key))) },
            )
        }
    })
}

@Composable
fun GenreScreen(nav: Nav, genre: String) {
    val songs = nav.library.genres.firstOrNull { it.first == genre }?.second ?: return
    val artists = remember(genre) { songs.groupBy { it.group }.toList().sortedByDescending { it.second.size } }
    LazyColumn(Modifier.fillMaxSize(), contentPadding = listPadding) {
        item {
            Column(Modifier.padding(horizontal = 16.dp)) {
                Text(genre, style = MaterialTheme.typography.headlineMedium)
                Text("${songs.size} songs · ${artists.size} artists", style = MaterialTheme.typography.bodySmall)
                PlayShuffle(
                    { nav.play(songs, 0, false, "genre:$genre") }, { nav.play(songs, 0, true, "genre:$genre") },
                    { nav.addTo(listOf(PlaylistEntry("genre", genre))) },
                )
            }
        }
        items(artists, key = { it.first }) { (name, s) ->
            val first = s.first()
            ListRow(name, "${s.size} songs", leading = {
                Cover(first.group + "\u0000" + (first.album ?: first.id), nav.library.uri(first), 48.dp, px = 128)
            }, onClick = { nav.openArtist(name) })
        }
    }
}

@Composable
fun PlaylistScreen(nav: Nav, id: String) {
    val (p, songs) = nav.library.playlists.firstOrNull { it.first.id == id } ?: return
    SongList(nav, songs, from = "playlist:$id", header = {
        Column(Modifier.padding(horizontal = 16.dp)) {
            Text(p.title, style = MaterialTheme.typography.headlineMedium)
            Text("${songs.size} songs", style = MaterialTheme.typography.bodySmall)
            PlayShuffle({ nav.play(songs, 0, false, "playlist:$id") }, { nav.play(songs, 0, true, "playlist:$id") })
        }
    })
}

@Composable
fun Message(title: String, body: String, button: String? = null, onButton: () -> Unit = {}) {
    Column(
        Modifier.fillMaxSize().padding(28.dp),
        verticalArrangement = Arrangement.Center, horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        androidx.compose.foundation.Image(
            androidx.compose.ui.res.painterResource(app.trackdigger.player.R.drawable.logo), null,
            Modifier.size(120.dp),
        )
        Spacer(Modifier.height(12.dp))
        Wordmark(34)
        Spacer(Modifier.height(18.dp))
        Text(title, style = MaterialTheme.typography.titleLarge)
        Spacer(Modifier.height(8.dp))
        Text(body, style = MaterialTheme.typography.bodyMedium, color = TD.muted)
        if (button != null) {
            Spacer(Modifier.height(18.dp))
            GradientButton(button, null, onButton)
        }
    }
}
