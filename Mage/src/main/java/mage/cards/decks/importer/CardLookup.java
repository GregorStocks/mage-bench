package mage.cards.decks.importer;

import mage.cards.repository.CardCriteria;
import mage.cards.repository.CardInfo;
import mage.cards.repository.CardRepository;
import mage.util.CardUtil;

import java.util.List;
import java.util.Locale;

/**
 * Deck import: helper class to mock cards repository
 *
 * @author JayDi85
 */
public class CardLookup {

    public static final CardLookup instance = new CardLookup();

    public CardInfo lookupCardInfo(String name) {
        return CardRepository.instance.findPreferredCoreExpansionCard(name);
    }

    public List<CardInfo> lookupCardInfo(CardCriteria criteria) {
        // can be override to make fake lookup, e.g. for tests
        return CardRepository.instance.findCards(criteria);
    }

    public CardInfo lookupCardInfo(String name, String set, String cardNumber) {
        String normalizedSet = (set == null || set.isEmpty()) ? null : set.toUpperCase(Locale.ENGLISH);
        String normalizedNumber = (cardNumber == null || cardNumber.isEmpty()) ? null : cardNumber;

        if (normalizedSet == null && normalizedNumber == null) {
            return lookupCardInfo(name);
        }

        // 1. Exact name + set + cardNumber (also split cards: 1 Expansion // Explosion (GRN) 224)
        CardInfo res = findCardByCriteria(name, normalizedSet, normalizedNumber);

        // 2. Multi-face / adventure / omen cards stored by front face name:
        // for deckstats / arena: 1 Emeritus of Ideation // Ancestral Recall (SOS) 306
        // for deckstats / moxfield: 1 Bloodline Recollector // Ancestral Craving (FRA) 427
        String frontName = (name != null && name.contains(" // ")) ? name.split(" // ", 2)[0].trim() : null;
        if (res == null && frontName != null) {
            res = findCardByCriteria(frontName, normalizedSet, normalizedNumber);
        }

        return res;
    }

    private CardInfo findCardByCriteria(String name, String set, String cardNumber) {
        CardCriteria cardCriteria = new CardCriteria();
        cardCriteria.name(name);
        if (set != null) {
            cardCriteria.setCodes(set);
        }
        if (cardNumber != null) {
            int intCardNumber = CardUtil.parseCardNumberAsInt(cardNumber);
            cardCriteria.minCardNumber(intCardNumber);
            cardCriteria.maxCardNumber(intCardNumber);
        }
        // The numeric index groups variants such as 6p and 6s. Respect the full requested printing.
        return lookupCardInfo(cardCriteria).stream()
                .filter(card -> cardNumber == null || cardNumber.equals(card.getCardNumber()))
                .findFirst()
                .orElse(null);
    }

}
