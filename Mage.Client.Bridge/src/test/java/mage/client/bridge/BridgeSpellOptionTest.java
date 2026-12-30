package mage.client.bridge;

import mage.cards.Card;
import mage.cards.CardSetInfo;
import mage.cards.b.BonecrusherGiant;
import mage.cards.p.PurgingStormbrood;
import mage.constants.Rarity;
import mage.util.ShortIdRegistry;
import mage.view.CardView;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;

class BridgeSpellOptionTest {

    @Test
    void adventureIsVisibleInHandAndOracleLookup() {
        Card giant = new BonecrusherGiant(UUID.randomUUID(),
                new CardSetInfo("Bonecrusher Giant", "ELD", "115", Rarity.RARE));
        checkSpellOption(giant, "Stomp", "{1}{R}", "2 damage to any target");
    }

    @Test
    void omenIsVisibleInHandAndOracleLookup() {
        Card dragon = new PurgingStormbrood(UUID.randomUUID(),
                new CardSetInfo("Purging Stormbrood", "TDM", "213", Rarity.UNCOMMON));
        checkSpellOption(dragon, "Absorb Essence", "{1}{W}", "hexproof until end of turn");
    }

    private static void checkSpellOption(Card card, String spell, String cost, String effect) {
        CardView view = new CardView(new CardView(card));
        var formatter = new BridgeCardFormatter(new BridgeViewLocator(new ShortIdRegistry("l"), ignored -> {}));
        var handRules = formatter.buildCardInfoMap(view).get("rules");
        var oracleRules = BridgeOracleTextService.buildCardFieldsMap(view).get("rules");

        assertThat(handRules).isEqualTo(oracleRules);
        assertThat(handRules.toString()).containsOnlyOnce(spell + " " + cost).contains(effect);
        assertThat(view.getRules().toString()).doesNotContain(effect);
        assertThat(view.getRightSplitRules().toString()).contains(effect);

        view.overrideRules(List.of("Overridden text"));
        assertThat(formatter.buildCardInfoMap(view).get("rules")).isEqualTo(List.of("Overridden text"));
    }
}
