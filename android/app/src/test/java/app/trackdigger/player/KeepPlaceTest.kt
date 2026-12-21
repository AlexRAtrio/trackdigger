package app.trackdigger.player

import android.net.Uri
import androidx.activity.ComponentActivity
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasScrollToNodeAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import app.trackdigger.player.ui.TrackDiggerTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** Opens the real main screen, scrolls down, goes into something and comes Back. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], qualifiers = "w411dp-h891dp")
class KeepPlaceTest {
    @get:Rule val rule = createAndroidComposeRule<ComponentActivity>()

    @Before fun open() {
        val songs = (100..299).flatMap { a ->
            (100..(if (a == 220) 160 else 101)).map { s ->
                Song("$a-$s", "$a/$s.mp3", "Song $a-$s", "Artist $a", genre = "Genre $a", duration = 60.0)
            }
        } + (100..199).map { Song("al$it", "al$it.mp3", "Track $it", "Zed", album = "Album $it", genre = "Pop") }
        val tree = Uri.parse("content://com.android.externalstorage.documents/tree/primary%3AMusic")
        val library = Library(LibraryIndex(songs = songs), tree)
        rule.setContent {
            TrackDiggerTheme { Main(library, PlayerConnection(rule.activity)) {} }
        }
    }

    private fun scrollTo(text: String) =
        rule.onNode(hasScrollToNodeAction()).performScrollToNode(hasText(text))

    private fun backButton() = rule.onNodeWithContentDescription("Back").performClick()

    private fun backGesture() = rule.runOnUiThread { rule.activity.onBackPressedDispatcher.onBackPressed() }

    @Test fun artistsListStaysWhereItWas() {
        for (back in listOf(::backButton, ::backGesture)) {
            scrollTo("Artist 220")
            rule.onNodeWithText("Artist 220").performClick()
            rule.onNodeWithText("Song 220-100").assertExists()
            back()
            rule.onNodeWithText("Artist 220").assertIsDisplayed()
            rule.onNodeWithText("Artist 100").assertDoesNotExist()
        }
    }

    @Test fun artistsListStaysAfterScrollingInsideTheArtistAndSwitchingTabs() {
        scrollTo("Artist 220")
        rule.onNodeWithText("Artist 220").performClick()
        scrollTo("Song 220-150")
        backButton()
        rule.onNodeWithText("Artist 220").assertIsDisplayed()
        rule.onNodeWithText("Genres").performClick()
        rule.onNodeWithText("Artists").performClick()
        rule.onNodeWithText("Artist 220").assertIsDisplayed()
        // opened again, the artist starts at the top
        rule.onNodeWithText("Artist 220").performClick()
        rule.onNodeWithText("Song 220-150").assertDoesNotExist()
    }

    @Test fun albumsStayWhereTheyWere() {
        rule.onNodeWithText("Albums").performClick()
        scrollTo("Album 180")
        rule.onNodeWithText("Album 180").performClick()
        backButton()
        rule.onNodeWithText("Album 180").assertIsDisplayed()
        rule.onNodeWithText("Album 100").assertDoesNotExist()
    }

    @Test fun anArtistStaysWhereItWasAfterOpeningOneOfItsAlbums() {
        scrollTo("Zed")
        rule.onNodeWithText("Zed").performClick()
        rule.onNodeWithText("Album 101").performClick()
        rule.onNodeWithText("Track 101").assertExists()
        backButton()
        rule.onNodeWithText("Album 101").assertExists()
        backButton()
        rule.onNodeWithText("Zed").assertIsDisplayed()
    }

    @Test fun newerVersions() {
        val body = """{"tag_name":"android-v0.3.10","assets":[{"name":"T.apk","browser_download_url":"https://x/T.apk"}]}"""
        assertEquals(Update("0.3.10", "https://x/T.apk"), Updates.parse(body, "0.3.9"))
        assertNull(Updates.parse(body, "0.3.10"))
        assertNull(Updates.parse(body, "0.4.0"))
    }
}
