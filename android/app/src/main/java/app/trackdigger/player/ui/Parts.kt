@file:OptIn(ExperimentalFoundationApi::class)

package app.trackdigger.player.ui

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.PlaylistAdd
import androidx.compose.material.icons.rounded.PlayArrow
import androidx.compose.material.icons.rounded.Shuffle
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.trackdigger.player.Library
import app.trackdigger.player.Song

fun mmss(seconds: Double?): String {
    if (seconds == null || seconds <= 0) return ""
    val s = seconds.toInt()
    return if (s >= 3600) "%d:%02d:%02d".format(s / 3600, s / 60 % 60, s % 60)
    else "%d:%02d".format(s / 60, s % 60)
}

/** TRACK in cyan and DIGGER in pink, like the logo. */
@Composable
fun Wordmark(size: Int = 30) {
    Text(
        buildAnnotatedString {
            withStyle(SpanStyle(color = TD.cyan, shadow = TD.outline)) { append("TRACK ") }
            withStyle(SpanStyle(color = TD.pink, shadow = TD.outline)) { append("DIGGER") }
        },
        fontFamily = TD.font, fontSize = size.sp, letterSpacing = 1.5.sp,
    )
}

@Composable
fun GradientButton(label: String, icon: ImageVector?, onClick: () -> Unit, modifier: Modifier = Modifier) {
    Row(
        modifier
            .clip(RoundedCornerShape(999.dp))
            .background(TD.gradient)
            .clickable(onClick = onClick)
            .padding(horizontal = 18.dp, vertical = 9.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (icon != null) {
            Icon(icon, null, tint = TD.text)
            Spacer(Modifier.width(6.dp))
        }
        Text(label, style = MaterialTheme.typography.labelLarge)
    }
}

@Composable
fun PlayShuffle(onPlay: () -> Unit, onShuffle: () -> Unit, onAdd: (() -> Unit)? = null) {
    Row(Modifier.padding(vertical = 8.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        GradientButton("Play", Icons.Rounded.PlayArrow, onPlay)
        GradientButton("Shuffle", Icons.Rounded.Shuffle, onShuffle)
        if (onAdd != null) {
            Row(
                Modifier.clip(RoundedCornerShape(999.dp)).glass(999).clickable(onClick = onAdd)
                    .padding(horizontal = 14.dp, vertical = 9.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Icon(Icons.AutoMirrored.Rounded.PlaylistAdd, "Add to playlist", tint = TD.text)
            }
        }
    }
}

/** What a long press on a song offers. */
class SongActions(
    val playNext: (Song) -> Unit,
    val addToQueue: (Song) -> Unit,
    val addToPlaylist: (Song) -> Unit,
    val isFavourite: (Song) -> Boolean,
    val toggleFavourite: (Song) -> Unit,
    val sendToReview: (Song) -> Unit,
    val openAlbum: (Song) -> Unit,
    val openArtist: (Song) -> Unit,
)

@Composable
fun SongRow(
    library: Library,
    song: Song,
    onClick: () -> Unit,
    actions: SongActions,
    showCover: Boolean = true,
    number: Int? = null,
    playing: Boolean = false,
) {
    var menu by remember { mutableStateOf(false) }
    Box {
        Row(
            Modifier
                .fillMaxWidth()
                .combinedClickable(onClick = onClick, onLongClick = { menu = true })
                .padding(horizontal = 14.dp, vertical = 7.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            if (showCover) {
                Cover(song.group + "\u0000" + (song.album ?: song.id), library.uri(song), 48.dp, px = 128)
                Spacer(Modifier.width(12.dp))
            } else if (number != null) {
                Text(
                    "$number", style = MaterialTheme.typography.bodySmall,
                    modifier = Modifier.width(34.dp),
                )
            }
            Column(Modifier.weight(1f)) {
                Text(
                    song.title, maxLines = 1, overflow = TextOverflow.Ellipsis,
                    style = MaterialTheme.typography.bodyLarge,
                    color = if (playing) TD.cyan else TD.text,
                )
                val sub = listOfNotNull(song.artistName, song.album).joinToString(" · ")
                Text(sub, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall)
            }
            Text(mmss(song.duration), style = MaterialTheme.typography.bodySmall)
        }
        DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
            DropdownMenuItem(text = { Text("Play next") }, onClick = { menu = false; actions.playNext(song) })
            DropdownMenuItem(text = { Text("Add to queue") }, onClick = { menu = false; actions.addToQueue(song) })
            DropdownMenuItem(
                text = { Text(if (actions.isFavourite(song)) "Remove from favourites" else "Add to favourites") },
                onClick = { menu = false; actions.toggleFavourite(song) },
            )
            DropdownMenuItem(text = { Text("Add to playlist…") }, onClick = { menu = false; actions.addToPlaylist(song) })
            if (song.album != null) {
                DropdownMenuItem(text = { Text("Go to album") }, onClick = { menu = false; actions.openAlbum(song) })
            }
            DropdownMenuItem(text = { Text("Go to artist") }, onClick = { menu = false; actions.openArtist(song) })
            DropdownMenuItem(text = { Text("Send to Review (on computer)") }, onClick = { menu = false; actions.sendToReview(song) })
        }
    }
}

@Composable
fun SectionTitle(text: String) {
    Text(
        text.uppercase(), style = MaterialTheme.typography.labelMedium, color = TD.muted,
        letterSpacing = 1.5.sp, modifier = Modifier.padding(start = 16.dp, top = 14.dp, bottom = 4.dp),
    )
}

@Composable
fun ListRow(title: String, subtitle: String?, leading: @Composable () -> Unit, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().clickable(onClick = onClick).padding(horizontal = 14.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        leading()
        Spacer(Modifier.width(12.dp))
        Column(Modifier.weight(1f)) {
            Text(title, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyLarge)
            if (subtitle != null) Text(subtitle, maxLines = 1, style = MaterialTheme.typography.bodySmall)
        }
    }
}

val listPadding = PaddingValues(bottom = 24.dp)
