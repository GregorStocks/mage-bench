package mage.client.observer;

import mage.cards.Card;
import mage.client.util.CardsViewUtil;
import mage.constants.PlayerAction;
import mage.remote.Session;
import mage.view.CardsView;
import mage.view.GameView;
import mage.view.PlayerView;
import mage.view.SimpleCardsView;

import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

/** Request each hand once and expose only the cards granted in this spectator's view. */
final class ObserverHands {
    private final Set<UUID> requested = new HashSet<>();

    void requestPermissions(Session session, UUID gameId, GameView view) {
        for (PlayerView player : view.getPlayers()) {
            UUID playerId = player.getPlayerId();
            if (!requested.add(playerId) || view.getWatchedHands().containsKey(player.getName())) {
                continue;
            }
            if (!session.sendPlayerAction(
                    PlayerAction.REQUEST_PERMISSION_TO_SEE_HAND_CARDS, gameId, playerId)) {
                throw new IllegalStateException("Could not request hand for " + player.getName());
            }
        }
    }

    static CardsView getHandCardsForPlayer(PlayerView player, GameView game, Map<String, Card> loadedCards) {
        String playerName = player.getName();
        Map<String, SimpleCardsView> watchedHands = game.getWatchedHands();
        if (watchedHands != null && watchedHands.containsKey(playerName)) {
            return CardsViewUtil.convertSimple(watchedHands.get(playerName), loadedCards);
        }
        return null;
    }
}
