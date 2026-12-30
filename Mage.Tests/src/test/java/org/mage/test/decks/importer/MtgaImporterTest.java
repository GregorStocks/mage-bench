package org.mage.test.decks.importer;

import mage.cards.decks.DeckCardLists;
import mage.cards.decks.importer.MtgaImporter;
import mage.cards.repository.CardScanner;
import org.junit.Assert;
import org.junit.Test;

import java.nio.file.Paths;

import static org.junit.Assert.assertEquals;

public class MtgaImporterTest {

    @Test
    public void testImport() {
        CardScanner.scan();
        MtgaImporter importer = new MtgaImporter();
        StringBuilder errors = new StringBuilder();
        DeckCardLists deck = importer.importDeck(
                Paths.get("src", "test", "data", "importer", "testdeck.mtga").toString(),
                errors,
                false
        );

        Assert.assertEquals("", errors.toString());
        assertEquals("6p", deck.getCards().get(8).getCardNumber());
        assertEquals("6s", deck.getCards().get(9).getCardNumber());
        TestDeckChecker.checker()
                .addMain("Niv-Mizzet Reborn", 2)
                .addMain("Teferi, Time Raveler", 1)
                .addMain("Dovin's Veto", 1)
                .addMain("Knight of Autumn", 1)
                .addMain("Expansion // Explosion", 1)
                .addMain("Forest", 1)
                .addMain("Teferi, Hero of Dominaria", 1)
                .addMain("Benalish Marshal", 3)

                .addSide("Unmoored Ego", 3)
                .addSide("Beacon Bolt", 1)

                .verify(deck, 11, 4);
    }

}