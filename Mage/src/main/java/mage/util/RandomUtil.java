package mage.util;

import java.awt.Color;
import java.util.Collection;
import java.util.Random;
import java.util.concurrent.Callable;
import java.util.function.Supplier;

/**
 * Created by IGOUDT on 5-9-2016.
 */
public final class RandomUtil {

    private record Streams(Random game, Random simulationSeeds) {
        Streams() {
            this(new Random(), new Random());
        }
    }

    private static final ThreadLocal<Streams> STREAMS = ThreadLocal.withInitial(Streams::new);

    private RandomUtil() {
    }

    public static Random getRandom() {
        return STREAMS.get().game();
    }

    /** The server reuses its worker threads. Scope both streams to this game only. */
    public static <T> T runWithFreshRandom(Supplier<T> game) {
        Streams previous = STREAMS.get();
        STREAMS.set(new Streams());
        try {
            return game.get();
        } finally {
            STREAMS.set(previous);
        }
    }

    private static <T> T runSimulation(long seed, Supplier<T> simulation) {
        return runWithFreshRandom(() -> {
            setSeed(seed);
            return simulation.get();
        });
    }

    /** Simulation setup can shuffle copied decks on the game thread itself. */
    public static <T> T runSimulation(Supplier<T> simulation) {
        return runSimulation(STREAMS.get().simulationSeeds().nextLong(), simulation);
    }

    /** Assign seeds in submission order, independently of scheduling and real game draws. */
    public static <T> Callable<T> forSimulation(Supplier<T> simulation) {
        long seed = STREAMS.get().simulationSeeds().nextLong();
        return () -> runSimulation(seed, simulation);
    }

    public static int nextInt() {
        return getRandom().nextInt();
    }

    public static int nextInt(int max) {
        return getRandom().nextInt(max);
    }

    public static boolean nextBoolean() {
        return getRandom().nextBoolean();
    }

    public static double nextDouble() {
        return getRandom().nextDouble();
    }

    public static Color nextColor() {
        return new Color(RandomUtil.nextInt(256), RandomUtil.nextInt(256), RandomUtil.nextInt(256));
    }

    public static void setSeed(long newSeed) {
        getRandom().setSeed(newSeed);
        STREAMS.get().simulationSeeds().setSeed(~newSeed);
    }

    public static <T> T randomFromCollection(Collection<T> collection) {
        if (collection.size() < 2) {
            return collection.stream().findFirst().orElse(null);
        }
        int rand = nextInt(collection.size());
        int count = 0;
        for (T current : collection) {
            if (count == rand) {
                return current;
            }
            count++;
        }
        return null;
    }
}
