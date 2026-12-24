package app.trackdigger.player.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Album
import androidx.compose.material.icons.rounded.Category
import androidx.compose.material.icons.rounded.Close
import androidx.compose.material.icons.rounded.Edit
import androidx.compose.material.icons.rounded.KeyboardArrowDown
import androidx.compose.material.icons.rounded.KeyboardArrowUp
import androidx.compose.material.icons.rounded.MusicNote
import androidx.compose.material.icons.rounded.Person
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.trackdigger.player.PlaylistStore

@Composable
fun OwnPlaylistScreen(nav: Nav, id: String, onDeleted: () -> Unit) {
    val p = nav.store.get(id) ?: return
    val songs = nav.library.expand(p)
    var renaming by remember { mutableStateOf(false) }
    var deleting by remember { mutableStateOf(false) }
    LazyColumn(Modifier.fillMaxSize(), contentPadding = listPadding) {
        item {
            Column(Modifier.padding(horizontal = 16.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(p.name, style = MaterialTheme.typography.headlineMedium, modifier = Modifier.weight(1f))
                    if (id != app.trackdigger.player.FAVOURITES) {
                        IconButton(onClick = { renaming = true }) { Icon(Icons.Rounded.Edit, "Rename", tint = TD.muted) }
                        IconButton(onClick = { deleting = true }) { Icon(Icons.Rounded.Close, "Delete playlist", tint = TD.muted) }
                    }
                }
                Text("${p.entries.size} steps · ${songs.size} songs", style = MaterialTheme.typography.bodySmall)
                PlayShuffle({ nav.play(songs, 0, false, "own:$id") }, { nav.play(songs, 0, true, "own:$id") })
                Text(
                    "Plays the steps in this order. Add songs, albums, artists or genres from anywhere with long-press or the + button.",
                    style = MaterialTheme.typography.bodySmall,
                )
            }
        }
        itemsIndexed(p.entries, key = { i, e -> "$i:${e.kind}:${e.ref}" }) { i, e ->
            val (title, sub) = nav.library.describe(e)
            Row(
                Modifier.fillMaxWidth().padding(start = 14.dp, end = 2.dp, top = 4.dp, bottom = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Icon(
                    when (e.kind) {
                        "album" -> Icons.Rounded.Album
                        "artist" -> Icons.Rounded.Person
                        "genre" -> Icons.Rounded.Category
                        else -> Icons.Rounded.MusicNote
                    },
                    null, tint = TD.cyan,
                )
                Spacer(Modifier.width(10.dp))
                Column(Modifier.weight(1f)) {
                    Text(title, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyLarge)
                    Text(sub, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall)
                }
                IconButton(onClick = { nav.store.move(id, i, i - 1) }, enabled = i > 0) {
                    Icon(Icons.Rounded.KeyboardArrowUp, "Move up", tint = if (i > 0) TD.text else TD.line)
                }
                IconButton(onClick = { nav.store.move(id, i, i + 1) }, enabled = i < p.entries.lastIndex) {
                    Icon(Icons.Rounded.KeyboardArrowDown, "Move down", tint = if (i < p.entries.lastIndex) TD.text else TD.line)
                }
                IconButton(onClick = { nav.store.removeAt(id, i) }) { Icon(Icons.Rounded.Close, "Remove", tint = TD.muted) }
            }
        }
    }
    if (renaming) {
        NameDialog("Rename playlist", p.name, onDismiss = { renaming = false }) { nav.store.rename(id, it); renaming = false }
    }
    if (deleting) {
        AlertDialog(
            onDismissRequest = { deleting = false },
            title = { Text("Delete “${p.name}”?") },
            text = { Text("Only the playlist goes; your music stays.") },
            confirmButton = { TextButton(onClick = { deleting = false; nav.store.delete(id); onDeleted() }) { Text("Delete") } },
            dismissButton = { TextButton(onClick = { deleting = false }) { Text("Cancel") } },
        )
    }
}

@Composable
fun NameDialog(title: String, initial: String, onDismiss: () -> Unit, onDone: (String) -> Unit) {
    var name by remember { mutableStateOf(initial) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title) },
        text = {
            OutlinedTextField(
                name, { name = it }, singleLine = true, placeholder = { Text("Name") },
                textStyle = MaterialTheme.typography.bodyLarge,
                colors = OutlinedTextFieldDefaults.colors(focusedBorderColor = TD.pink, cursorColor = TD.pink),
            )
        },
        confirmButton = { TextButton(onClick = { onDone(name) }) { Text("OK") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

/** "Add to playlist…": pick one of yours, or make a new one with this in it. */
@Composable
fun PickPlaylistDialog(store: PlaylistStore, onDismiss: () -> Unit, onPick: (String?) -> Unit) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Add to playlist") },
        text = {
            LazyColumn(Modifier.heightIn(max = 360.dp)) {
                item {
                    Text(
                        "+ New playlist", style = MaterialTheme.typography.bodyLarge, color = TD.pink,
                        modifier = Modifier.fillMaxWidth().clickable { onPick(null) }.padding(vertical = 10.dp),
                    )
                }
                items(store.all, key = { it.id }) { p ->
                    Text(
                        p.name, style = MaterialTheme.typography.bodyLarge,
                        modifier = Modifier.fillMaxWidth().clickable { onPick(p.id) }.padding(vertical = 10.dp),
                    )
                }
            }
        },
        confirmButton = {},
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

@Composable
fun ReportDialog(onDismiss: () -> Unit, onSend: (String) -> Unit) {
    var text by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Report a problem") },
        text = {
            Column {
                Text(
                    "What happened? The screen you're on and the song playing are added for you. " +
                        "It reaches the computer next time TrackDigger runs there.",
                    style = MaterialTheme.typography.bodySmall,
                )
                OutlinedTextField(
                    text, { text = it }, Modifier.fillMaxWidth().heightIn(min = 120.dp).padding(top = 8.dp),
                    textStyle = MaterialTheme.typography.bodyLarge,
                    colors = OutlinedTextFieldDefaults.colors(focusedBorderColor = TD.pink, cursorColor = TD.pink),
                )
            }
        },
        confirmButton = { TextButton(onClick = { if (text.isNotBlank()) onSend(text.trim()) }) { Text("Send") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}
