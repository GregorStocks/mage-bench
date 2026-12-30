

package mage.client.util.audio;

import org.apache.log4j.Logger;

import java.io.File;
import java.io.IOException;

import javax.sound.sampled.AudioInputStream;
import javax.sound.sampled.AudioSystem;
import javax.sound.sampled.UnsupportedAudioFileException;

/**
 *
 * @author LevelX2
 */
public class MageClip {
    private static final Logger log = Logger.getLogger(MageClip.class);

    private final String filename;
    private final byte[] buf;

    public MageClip(String filename) {
        this.filename = filename;
        this.buf = loadStream();
    }

    private byte[] loadStream() {
        File file = new File(filename);
        try (AudioInputStream soundIn = AudioSystem.getAudioInputStream(file)) {
            return soundIn.readAllBytes();
        } catch (UnsupportedAudioFileException | IOException e) {
            log.warn("Failed to read " + filename, e);
            return null;
        }
    }

    public byte[] getBuffer() {
        return buf;
    }

    public String getFilename() {
        return filename;
    }

}
