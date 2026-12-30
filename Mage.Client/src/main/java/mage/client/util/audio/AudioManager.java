package mage.client.util.audio;

import mage.client.constants.Constants;
import mage.client.dialog.PreferencesDialog;
import org.apache.log4j.Logger;

import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Manager class for playing audio files.
 *
 * @author nantuko
 */
public class AudioManager {

    private static final Logger log = Logger.getLogger(AudioManager.class);

    // Creating the manager opens the mixer and starts the sound thread pool.
    // Defer both until a client actually requests an enabled sound.
    private static final class Holder {
        private static final AudioManager INSTANCE = new AudioManager();
    }

    private final Map<String, MageClip> clips = new ConcurrentHashMap<>();
    private LinePool linePool;

    public AudioManager() {
        try {
            linePool = new LinePool();
        } catch (Exception e) {
            log.warn("Failed to initialize AudioManager (can't find compatible sound device). No sounds will be played.");
        }
    }

    public static AudioManager getManager() {
        return Holder.INSTANCE;
    }

    public static void playNextPage() {
        playClip("OnPrevPage.wav", AudioGroup.OtherSounds);
    }

    public static void playPrevPage() {
        playClip("OnPrevPage.wav", AudioGroup.OtherSounds);
    }

    public static void playAnotherTab() {
        playClip("OnNextPage.wav", AudioGroup.OtherSounds);
    }

    public static void playNextPhase() {
        playClip("OnNextPhase.wav", AudioGroup.GameSounds);
    }

    public static void playEndTurn() {
        playClip("OnEndTurn.wav", AudioGroup.GameSounds);
    }

    public static void playTapPermanent() {
        playClip("OnTapPermanent.wav", AudioGroup.GameSounds);
    }

    public static void playSummon() {
        playClip("OnSummon.wav", AudioGroup.GameSounds);
    }

    public static void playDiedCreature() {
        playClip("OnSummon-.wav", AudioGroup.GameSounds);
    }

    public static void playDraw() {
        playClip("OnDraw.wav", AudioGroup.GameSounds);
    }

    public static void playButtonOk() {
        playClip("OnButtonOk.wav", AudioGroup.GameSounds);
    }

    public static void playButtonCancel() {
        playClip("OnButtonCancel.wav", AudioGroup.SkipSounds);
    }

    public static void playAttack() {
        playClip("OnAttack.wav", AudioGroup.GameSounds);
    }

    public static void playBlock() {
        playClip("OnBlock.wav", AudioGroup.GameSounds);
    }

    public static void playAddPermanent() {
        playClip("OnAddPermanent.wav", AudioGroup.GameSounds);
    }

    public static void playAddArtifact() {
        playClip("OnAddArtifact.wav", AudioGroup.GameSounds);
    }

    public static void playStackNew() {
        playClip("OnStackNew.wav", AudioGroup.GameSounds);
    }

    public static void playOnHover() {
        playClip("OnHover.wav", AudioGroup.GameSounds);
    }

    public static void playOnCountdown1() {
        playClip("OnCountdown1.wav", AudioGroup.DraftSounds);
    }

    public static void playOnDraftSelect() {
        playClip("OnDraftSelect.wav", AudioGroup.DraftSounds);
    }

    public static void playOnSkipButton() {
        playClip("OnSkipButton.wav", AudioGroup.SkipSounds);
    }

    public static void playOnSkipButtonCancel() {
        playClip("OnSkipButtonCancel.wav", AudioGroup.SkipSounds);
    }

    public static void playPlayerJoinedTable() {
        playClip("OnPlayerJoined.wav", AudioGroup.OtherSounds);
    }

    public static void playGameCanStart() {
        playClip("GameCanStart.wav", AudioGroup.OtherSounds);
    }

    public static void playYourGameStarted() {
        playClip("OnGameStart.wav", AudioGroup.OtherSounds);
    }

    public static void playTournamentStarted() {
        playClip("OnTournamentStart.wav", AudioGroup.OtherSounds);
    }

    public static void playPlayerWhispered() {
        playClip("OnPlayerWhispered.wav", AudioGroup.OtherSounds);
    }

    public static void playPlayerSubmittedDeck() {
        playClip("OnPlayerSubmittedDeck.wav", AudioGroup.OtherSounds);
    }

    public static void playPlayerLeft() {
        playClip("OnPlayerLeft.wav", AudioGroup.OtherSounds);
    }

    public static void playPlayerQuitTournament() {
        playClip("OnPlayerQuitTournament.wav", AudioGroup.OtherSounds);
    }

    public static void playPlayerLost() {
        playClip("OnPlayerLost.wav", AudioGroup.GameSounds);
    }

    public static void playPlayerWon() {
        playClip("OnPlayerWon.wav", AudioGroup.GameSounds);
    }

    public static void playFeedbackNeeded() {
        playClip("FeedbackNeeded.wav", AudioGroup.GameSounds);
    }

    static boolean audioGroupEnabled(AudioGroup group) {
        if (Boolean.getBoolean("xmage.observer.noWindow")) {
            return false;
        }
        String key = switch (group) {
            case GameSounds -> PreferencesDialog.KEY_SOUNDS_GAME_ON;
            case DraftSounds -> PreferencesDialog.KEY_SOUNDS_DRAFT_ON;
            case SkipSounds -> PreferencesDialog.KEY_SOUNDS_SKIP_BUTTONS_ON;
            case OtherSounds -> PreferencesDialog.KEY_SOUNDS_OTHER_ON;
        };
        return "true".equals(PreferencesDialog.getCachedValue(key, "true"));
    }

    private static void playClip(String filename, AudioGroup group) {
        if (!audioGroupEnabled(group)) {
            return;
        }
        AudioManager manager = getManager();
        MageClip clip = manager.clips.computeIfAbsent(filename,
                name -> new MageClip(Constants.BASE_SOUND_PATH + name));
        if (clip.getBuffer() != null) {
            manager.play(clip);
        }
    }

    public void play(final MageClip mageClip) {
        if (linePool != null) {
            linePool.playSound(mageClip);
        }
    }

}
