package mage.client.util.audio;

import mage.client.constants.Constants;
import mage.client.dialog.PreferencesDialog;
import org.junit.After;
import org.junit.Before;
import org.junit.Test;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertTrue;

public class ObserverAudioTest {
    private static final String NO_WINDOW = "xmage.observer.noWindow";
    private String originalNoWindow;

    @Before
    public void saveWindowMode() {
        originalNoWindow = System.clearProperty(NO_WINDOW);
    }

    @After
    public void restoreWindowMode() {
        if (originalNoWindow == null) {
            System.clearProperty(NO_WINDOW);
        } else {
            System.setProperty(NO_WINDOW, originalNoWindow);
        }
    }

    @Test
    public void noWindowMutesEveryGroupWithoutChangingPreferences() {
        boolean userSetting = AudioManager.audioGroupEnabled(AudioGroup.GameSounds);
        System.setProperty(NO_WINDOW, "true");
        for (AudioGroup group : AudioGroup.values()) {
            assertFalse(group.name(), AudioManager.audioGroupEnabled(group));
        }
        AudioManager.playAddPermanent();
        AudioManager.playFeedbackNeeded();
        System.clearProperty(NO_WINDOW);
        assertEquals(userSetting, AudioManager.audioGroupEnabled(AudioGroup.GameSounds));
    }

    @Test
    public void windowedObserverUsesTheDesktopSettingsAndSoundFiles() {
        assertSetting(AudioGroup.GameSounds, PreferencesDialog.KEY_SOUNDS_GAME_ON);
        assertSetting(AudioGroup.DraftSounds, PreferencesDialog.KEY_SOUNDS_DRAFT_ON);
        assertSetting(AudioGroup.SkipSounds, PreferencesDialog.KEY_SOUNDS_SKIP_BUTTONS_ON);
        assertSetting(AudioGroup.OtherSounds, PreferencesDialog.KEY_SOUNDS_OTHER_ON);
        for (String file : new String[]{"OnAddPermanent.wav", "OnTapPermanent.wav", "FeedbackNeeded.wav"}) {
            byte[] buffer = new MageClip(Constants.BASE_SOUND_PATH + file).getBuffer();
            assertNotNull(file, buffer);
            assertTrue(file, buffer.length > 0);
        }
    }

    private static void assertSetting(AudioGroup group, String key) {
        assertEquals("true".equals(PreferencesDialog.getCachedValue(key, "true")), AudioManager.audioGroupEnabled(group));
    }
}
