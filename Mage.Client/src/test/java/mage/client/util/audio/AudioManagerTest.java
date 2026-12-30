package mage.client.util.audio;

import mage.client.constants.Constants;
import mage.client.dialog.PreferencesDialog;
import org.junit.Test;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertTrue;

public class AudioManagerTest {
    @Test
    public void desktopUsesTheConfiguredSettingsAndSoundFiles() {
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
