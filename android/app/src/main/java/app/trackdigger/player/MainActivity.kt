package app.trackdigger.player

import android.Manifest
import android.app.SearchManager
import android.provider.MediaStore
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.ArrowBack
import androidx.compose.material.icons.automirrored.rounded.QueueMusic
import androidx.compose.material.icons.rounded.Album
import androidx.compose.material.icons.rounded.Category
import androidx.compose.material.icons.rounded.MoreVert
import androidx.compose.material.icons.rounded.Person
import androidx.compose.material.icons.rounded.Search
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.unit.dp
import app.trackdigger.player.ui.AlbumGrid
import app.trackdigger.player.ui.AlbumScreen
import app.trackdigger.player.ui.ArtistScreen
import app.trackdigger.player.ui.ArtistsTab
import app.trackdigger.player.ui.Backdrop
import app.trackdigger.player.ui.GenreScreen
import app.trackdigger.player.ui.GenresTab
import app.trackdigger.player.ui.Message
import app.trackdigger.player.ui.MiniPlayer
import app.trackdigger.player.ui.Nav
import app.trackdigger.player.ui.NameDialog
import app.trackdigger.player.ui.NowPlaying
import app.trackdigger.player.ui.OwnPlaylistScreen
import app.trackdigger.player.ui.PickPlaylistDialog
import app.trackdigger.player.ui.ReportDialog
import app.trackdigger.player.ui.PlaylistScreen
import app.trackdigger.player.ui.PlaylistsTab
import app.trackdigger.player.ui.SearchTab
import app.trackdigger.player.ui.SongActions
import app.trackdigger.player.ui.TD
import app.trackdigger.player.ui.TrackDiggerTheme
import app.trackdigger.player.ui.Wordmark
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

class MainActivity : ComponentActivity() {
    /** "Play Norah Jones on TrackDigger" from Gemini / Google Assistant, waiting to be played. */
    private val voice = mutableStateOf<String?>(null)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        handle(intent)
        setContent { TrackDiggerTheme { App(voice.value) { voice.value = null } } }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handle(intent)
    }

    private fun handle(intent: Intent?) {
        if (intent?.action == MediaStore.INTENT_ACTION_MEDIA_PLAY_FROM_SEARCH) {
            voice.value = intent.getStringExtra(SearchManager.QUERY) ?: ""
        }
    }
}

enum class Tab(val label: String) { Artists("Artists"), Albums("Albums"), Genres("Genres"), Playlists("Playlists"), Search("Search") }

sealed interface Route {
    data class Artist(val name: String) : Route
    data class Album(val key: String) : Route
    data class Genre(val name: String) : Route
    data class Playlist(val id: String) : Route
    data class Own(val id: String) : Route
    data object Playing : Route
}

private const val FOLDER = "folder"

@Composable
fun App(voice: String?, onVoiceDone: () -> Unit) {
    val context = LocalContext.current
    val prefs = remember { PlaybackService.prefs(context) }
    var folder by remember { mutableStateOf(prefs.getString(FOLDER, null)?.let(Uri::parse)) }
    var library by remember { mutableStateOf<Library?>(null) }
    var loading by remember { mutableStateOf(false) }
    var stamp by remember { mutableStateOf(0L) }
    val player = remember { PlayerConnection(context.applicationContext) }

    val pick = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
        if (uri != null) {
            context.contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
            prefs.edit().putString(FOLDER, uri.toString()).apply()
            folder = uri
        }
    }
    val notify = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {}
    LaunchedEffect(Unit) {
        if (Build.VERSION.SDK_INT >= 33) notify.launch(Manifest.permission.POST_NOTIFICATIONS)
    }

    DisposableEffect(Unit) {
        player.connect()
        onDispose { player.release() }
    }
    LaunchedEffect(Unit) { while (true) { player.tick(); delay(500) } }
    LaunchedEffect(voice, player.connected) {
        if (voice != null && player.connected) { player.playSearch(voice); onVoiceDone() }
    }

    // Load the index, and again whenever Syncthing brings a new one.
    LaunchedEffect(folder) {
        val tree = folder ?: return@LaunchedEffect
        while (true) {
            val now = withContext(Dispatchers.IO) { Library.indexStamp(context, tree) }
            if (now != stamp || library == null) {
                loading = library == null
                val lib = withContext(Dispatchers.IO) { Library.load(context, tree) }
                if (lib != null) library = lib
                stamp = now
                loading = false
            }
            delay(30_000)
        }
    }

    Backdrop {
        val lib = library
        when {
            folder == null -> Message(
                "Choose your music folder",
                "Pick the folder Syncthing fills with your TrackDigger library (for example Music/TrackDigger).",
                "Choose folder",
            ) { pick.launch(null) }
            lib == null && loading -> Message("Opening your library…", "")
            lib == null -> Message(
                "No library index in this folder",
                "TrackDigger 0.16 or later writes .trackdigger-library.json into the library. Start TrackDigger on the computer, let Syncthing copy it, or choose another folder.",
                "Choose another folder",
            ) { pick.launch(null) }
            else -> Main(lib, player) { pick.launch(null) }
        }
    }
}

/**
 * Shows the open screen and remembers the others exactly as you left them (scroll position,
 * sort order, search text), so Back returns to the same spot. Every tab keeps its place; a
 * screen you went Back from is forgotten, so opening it again starts at the top.
 */
@Composable
private fun KeepPlace(tab: Tab, stack: List<Route>, content: @Composable () -> Unit) {
    val holder = rememberSaveableStateHolder()
    val open = remember { mutableSetOf<String>() }
    val live = stack.mapIndexed { i, r -> "$i:$r" }
    LaunchedEffect(live) {
        (open - live.toSet()).forEach { holder.removeState(it); open.remove(it) }
        open.addAll(live)
    }
    holder.SaveableStateProvider(live.lastOrNull() ?: "tab:${tab.name}") { content() }
}

@Composable
internal fun Main(library: Library, player: PlayerConnection, onFolder: () -> Unit) {
    var tab by rememberSaveable { mutableStateOf(Tab.Artists) }
    val stack = remember { mutableStateListOf<Route>() }
    BackHandler(enabled = stack.isNotEmpty()) { stack.removeAt(stack.lastIndex) }
    val context = LocalContext.current
    val store = remember { PlaylistStore(context) }
    val reports = remember { Reports(context) }
    var adding by remember { mutableStateOf<List<PlaylistEntry>?>(null) }
    var naming by remember { mutableStateOf<List<PlaylistEntry>?>(null) }
    var reporting by remember { mutableStateOf(false) }
    var menu by remember { mutableStateOf(false) }
    var waiting by remember { mutableStateOf(reports.pending().size) }
    var update by remember { mutableStateOf<Update?>(null) }
    LaunchedEffect(Unit) {
        while (true) { update = Updates.check() ?: update; delay(6 * 3_600_000L) }
    }
    val scope = rememberCoroutineScope()
    LaunchedEffect(library.index.reportUrl) {
        while (true) { waiting = reports.flush(library.index.reportUrl); delay(5 * 60_000) }
    }

    fun sendToReview(id: String, label: String) {
        reports.add(Report(kind = "review", song = id, text = "Send to Review: $label"))
        waiting = reports.pending().size
        android.widget.Toast.makeText(context, "Sent to Review: $label", android.widget.Toast.LENGTH_SHORT).show()
        scope.launch { waiting = reports.flush(library.index.reportUrl) }
    }
    val review = ::sendToReview

    val nav = Nav(
        library = library,
        play = { songs, start, shuffled, from -> player.play(library, songs, start, shuffled, from) },
        actions = SongActions(
            playNext = { player.playNext(library, listOf(it)) },
            addToQueue = { player.addToQueue(library, listOf(it)) },
            addToPlaylist = { adding = listOf(PlaylistEntry("song", it.id)) },
            isFavourite = { store.isFavourite(it.id) },
            toggleFavourite = { store.toggleFavourite(it.id) },
            sendToReview = { review(it.id, "${it.artistName} – ${it.title}") },
            openAlbum = { s -> stack.add(Route.Album(s.group + "\u0000" + s.album)) },
            openArtist = { s -> stack.add(Route.Artist(s.group)) },
        ),
        openArtist = { stack.add(Route.Artist(it)) },
        openAlbum = { stack.add(Route.Album(it)) },
        openGenre = { stack.add(Route.Genre(it)) },
        openPlaylist = { stack.add(Route.Playlist(it)) },
        playingId = player.current?.mediaId,
        store = store,
        addTo = { adding = it },
        openOwn = { stack.add(Route.Own(it)) },
        newPlaylist = { naming = emptyList() },
    )

    Column(Modifier.fillMaxSize().statusBarsPadding()) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 6.dp, vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            if (stack.isNotEmpty()) {
                IconButton(onClick = { stack.removeAt(stack.lastIndex) }) {
                    Icon(Icons.AutoMirrored.Rounded.ArrowBack, "Back", tint = TD.text)
                }
            } else {
                androidx.compose.foundation.Image(painterResource(R.drawable.logo), null, Modifier.padding(start = 8.dp).size(40.dp))
                Spacer(Modifier.width(8.dp))
            }
            Wordmark(28)
            Spacer(Modifier.weight(1f))
            Box {
                IconButton(onClick = { menu = true }) { Icon(Icons.Rounded.MoreVert, "Menu", tint = TD.muted) }
                DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                    DropdownMenuItem(
                        text = { Text(if (waiting > 0) "Report a problem ($waiting waiting)" else "Report a problem") },
                        onClick = { menu = false; reporting = true },
                    )
                    DropdownMenuItem(text = { Text("Change music folder") }, onClick = { menu = false; onFolder() })
                    DropdownMenuItem(
                        text = { Text("Version ${BuildConfig.VERSION_NAME}", color = TD.muted) },
                        onClick = {}, enabled = false,
                    )
                }
            }
        }
        update?.let { u ->
            Row(
                Modifier.fillMaxWidth().background(TD.violet.copy(alpha = 0.6f))
                    .clickable { context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(u.url))) }
                    .padding(horizontal = 16.dp, vertical = 10.dp),
            ) { Text("Version ${u.version} is out. Tap to download it.", color = Color.White) }
        }
        Box(Modifier.weight(1f)) {
            KeepPlace(tab, stack) { when (val r = stack.lastOrNull()) {
                null -> when (tab) {
                    Tab.Artists -> ArtistsTab(nav)
                    Tab.Albums -> AlbumGrid(nav, library.albums)
                    Tab.Genres -> GenresTab(nav)
                    Tab.Playlists -> PlaylistsTab(nav)
                    Tab.Search -> SearchTab(nav)
                }
                is Route.Artist -> ArtistScreen(nav, r.name)
                is Route.Album -> AlbumScreen(nav, r.key)
                is Route.Genre -> GenreScreen(nav, r.name)
                is Route.Playlist -> PlaylistScreen(nav, r.id)
                is Route.Own -> OwnPlaylistScreen(nav, r.id) { stack.removeAt(stack.lastIndex) }
                Route.Playing -> NowPlaying(player, store, onReview = review) { stack.add(Route.Artist(it)) }
            } }
        }
        if (stack.lastOrNull() != Route.Playing) {
            MiniPlayer(player) { stack.add(Route.Playing) }
        }
        NavigationBar(containerColor = Color(0xCC0B0820)) {
            Tab.entries.forEach { t ->
                NavigationBarItem(
                    selected = tab == t && stack.isEmpty(),
                    onClick = { tab = t; stack.clear() },
                    icon = {
                        Icon(
                            when (t) {
                                Tab.Artists -> Icons.Rounded.Person
                                Tab.Albums -> Icons.Rounded.Album
                                Tab.Genres -> Icons.Rounded.Category
                                Tab.Playlists -> Icons.AutoMirrored.Rounded.QueueMusic
                                Tab.Search -> Icons.Rounded.Search
                            },
                            t.label,
                        )
                    },
                    label = { Text(t.label) },
                    colors = NavigationBarItemDefaults.colors(
                        selectedIconColor = Color.White, selectedTextColor = TD.text,
                        indicatorColor = TD.violet.copy(alpha = 0.6f),
                        unselectedIconColor = TD.muted, unselectedTextColor = TD.muted,
                    ),
                )
            }
        }
    }
    adding?.let { entries ->
        PickPlaylistDialog(store, onDismiss = { adding = null }) { id ->
            if (id == null) naming = entries else store.add(id, entries)
            adding = null
        }
    }
    naming?.let { entries ->
        NameDialog("New playlist", "", onDismiss = { naming = null }) { name ->
            val p = store.create(name, entries)
            naming = null
            if (entries.isEmpty()) stack.add(Route.Own(p.id))
        }
    }
    if (reporting) {
        ReportDialog(onDismiss = { reporting = false }) { text ->
            reporting = false
            val where = when (val r = stack.lastOrNull()) {
                null -> tab.label
                is Route.Artist -> "Artist ${r.name}"
                is Route.Album -> "Album ${r.key.substringAfter('\u0000')}"
                is Route.Genre -> "Genre ${r.name}"
                is Route.Playlist -> "Playlist ${r.id}"
                is Route.Own -> "Own playlist ${store.get(r.id)?.name}"
                Route.Playing -> "Now playing"
            }
            val song = player.current?.mediaMetadata?.let { "${it.artist} – ${it.title}" }
            val ctx = buildMap {
                put("screen", where)
                put("app", BuildConfig.VERSION_NAME)
                put("phone", "${Build.MANUFACTURER} ${Build.MODEL}, Android ${Build.VERSION.RELEASE}")
                if (song != null) put("song", song)
                player.current?.mediaId?.let { put("song_id", it) }
            }
            reports.add(Report(text = text, context = ctx))
            waiting = reports.pending().size
            scope.launch { waiting = reports.flush(library.index.reportUrl) }
        }
    }
}
