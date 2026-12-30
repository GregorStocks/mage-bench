package mage.client.bridge.processor;

import mage.game.BridgeLogEntry;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

class BridgeGameLogStateTest {

    @Test
    void outgoingChatPublishesImmediatelyAndSuppressesEcho() {
        BridgeGameLogState state = new BridgeGameLogState();

        state.recordOutgoingChatMessage("Alice", "glhf", 1_000L, 30_000L);
        state.recordTalkMessage("Alice", "Alice", "glhf", 1_100L, 30_000L);

        BridgePublishedGameLog published = state.publishedGameLog();
        assertThat(published.nextCursor()).isEqualTo(1);
        assertThat(published.entries()).hasSize(1);
        assertThat(published.entries().getFirst().rendered()).isEqualTo("[Chat] Alice: glhf");
    }

    @Test
    void outgoingChatSuppressesOnlyMatchingEchoMessage() {
        BridgeGameLogState state = new BridgeGameLogState();

        state.recordOutgoingChatMessage("Alice", "first", 1_000L, 30_000L);
        state.recordOutgoingChatMessage("Alice", "second", 1_100L, 30_000L);
        state.recordTalkMessage("Alice", "Alice", "first", 1_200L, 30_000L);
        state.recordTalkMessage("Alice", "Alice", "third", 1_300L, 30_000L);

        BridgePublishedGameLog published = state.publishedGameLog();
        assertThat(published.entries()).extracting(BridgePublishedLogEntry::rendered)
            .containsExactly(
                "[Chat] Alice: first",
                "[Chat] Alice: second",
                "[Chat] Alice: third"
            );
    }

    @Test
    void outgoingChatPublishesInOrderWithBridgeEvents() {
        BridgeGameLogState state = new BridgeGameLogState();

        state.recordFetchedBridgeEvents(List.of(
            bridgeLogEntry(0, "BEGIN_TURN", 1, "Alice", "Alice", null, null),
            bridgeLogEntry(1, "LAND_PLAYED", 1, "Alice", "Alice", "Mountain", null)
        ));
        state.recordOutgoingChatMessage("Alice", "glhf", 1_000L, 30_000L);

        BridgePublishedGameLog published = state.publishedGameLog();
        assertThat(published.entries()).extracting(entry ->
            entry.isBridgeEvent() ? entry.bridgeEvent().type() : entry.rendered()
        ).containsExactly("BEGIN_TURN", "LAND_PLAYED", "[Chat] Alice: glhf");
    }

    @Test
    void delayedEventsFillGapsWithoutRepublishingEventsOrMovingChatCursors() {
        BridgeGameLogState state = new BridgeGameLogState();
        var turn = bridgeLogEntry(0, "BEGIN_TURN", 1, "Alice", "Alice", null, null);
        var land = bridgeLogEntry(1, "LAND_PLAYED", 1, "Alice", "Alice", "Mountain", null);
        var spell = bridgeLogEntry(2, "SPELL_CAST", 1, "Alice", "Alice", "Shock", "Bob");

        state.recordFetchedBridgeEvents(List.of(turn, spell));
        state.recordOutgoingChatMessage("Alice", "glhf", 1_000L, 30_000L);
        var before = state.publishedGameLog();
        state.recordFetchedBridgeEvents(List.of(turn, land, spell));
        state.recordFetchedBridgeEvents(List.of(land));

        var after = state.publishedGameLog();
        assertThat(before.nextCursor()).isEqualTo(2);
        assertThat(after.entries()).startsWith(before.entries().toArray(BridgePublishedLogEntry[]::new));
        assertThat(after.entries()).extracting(BridgePublishedLogEntry::seq).containsExactly(0, 1, 2, 3);
        assertThat(after.entries()).extracting(entry ->
            entry.isBridgeEvent() ? entry.bridgeEvent().type() : entry.rendered()
        ).containsExactly("BEGIN_TURN", "[Chat] Alice: glhf", "LAND_PLAYED", "SPELL_CAST");
    }

    @Test
    void waitsForTheFirstEventAndDiscardsBufferedEventsOnReset() {
        BridgeGameLogState state = new BridgeGameLogState();
        var turn = bridgeLogEntry(0, "BEGIN_TURN", 1, "Alice", "Alice", null, null);
        var land = bridgeLogEntry(1, "LAND_PLAYED", 1, "Alice", "Alice", "Mountain", null);

        state.recordFetchedBridgeEvents(List.of(land));
        assertThat(state.publishedGameLog().entries()).isEmpty();
        state.recordFetchedBridgeEvents(List.of(turn));
        assertThat(state.publishedGameLog().entries()).extracting(BridgePublishedLogEntry::bridgeEvent)
            .containsExactly(turn, land);

        state.reset();
        state.recordFetchedBridgeEvents(List.of(land));
        state.reset();
        state.recordFetchedBridgeEvents(List.of(turn));
        assertThat(state.publishedGameLog().entries()).extracting(BridgePublishedLogEntry::bridgeEvent)
            .containsExactly(turn);
    }

    private static BridgeLogEntry bridgeLogEntry(
            int index,
            String type,
            int turn,
            String activePlayer,
            String player,
            String cardName,
            String targetName) {
        return new BridgeLogEntry(
            index,
            index,
            type,
            turn,
            "PRECOMBAT_MAIN",
            "PRECOMBAT_MAIN",
            activePlayer,
            player,
            cardName,
            targetName,
            0,
            true
        );
    }
}
