package mage.client.bridge.processor;

import mage.client.bridge.PendingAction;

import java.util.Objects;

public final class BridgeDecisionState {
    private PendingAction pendingAction = null;
    private long decisionNumber;
    private BridgeChooseActionFlow pendingChooseActionFlow = null;
    private BridgePassPriorityFlow pendingPassPriorityFlow = null;
    private Runnable pendingActionChangedListener = () -> {};

    public PendingAction pendingAction() {
        return pendingAction;
    }

    public PendingAction replacePendingAction(PendingAction nextAction) {
        PendingAction previousAction = replacePendingActionWithoutNotify(nextAction);
        pendingActionChangedListener.run();
        return previousAction;
    }

    public PendingAction replacePendingActionWithoutNotify(PendingAction nextAction) {
        PendingAction previousAction = pendingAction;
        pendingAction = nextAction;
        if (nextAction != null) {
            decisionNumber++;
        }
        return previousAction;
    }

    /** A new callback starts a new decision. Restoring one after an invalid choice does not. */
    public long decisionNumber() {
        return decisionNumber;
    }

    public void restorePendingAction(PendingAction action) {
        pendingAction = action;
        pendingActionChangedListener.run();
    }

    public boolean clearPendingActionIfCurrent(PendingAction action) {
        if (pendingAction == action) {
            pendingAction = null;
            pendingActionChangedListener.run();
            return true;
        }
        return false;
    }

    public void restorePendingActionIfEmpty(PendingAction action) {
        if (pendingAction == null) {
            pendingAction = action;
            pendingActionChangedListener.run();
        }
    }

    public boolean hasPendingAction() {
        return pendingAction != null;
    }

    public BridgeChooseActionFlow pendingChooseActionFlow() {
        return pendingChooseActionFlow;
    }

    public void setPendingChooseActionFlow(BridgeChooseActionFlow flow) {
        pendingChooseActionFlow = flow;
    }

    public void clearPendingChooseActionFlowIfCurrent(BridgeChooseActionFlow flow) {
        if (pendingChooseActionFlow == flow) {
            pendingChooseActionFlow = null;
        }
    }

    public BridgePassPriorityFlow pendingPassPriorityFlow() {
        return pendingPassPriorityFlow;
    }

    public void setPendingPassPriorityFlow(BridgePassPriorityFlow flow) {
        pendingPassPriorityFlow = flow;
    }

    public void clearPendingPassPriorityFlowIfCurrent(BridgePassPriorityFlow flow) {
        if (pendingPassPriorityFlow == flow) {
            pendingPassPriorityFlow = null;
        }
    }

    public void setPendingActionChangedListener(Runnable listener) {
        pendingActionChangedListener = Objects.requireNonNull(listener);
    }

    public void notifyPendingActionChanged() {
        pendingActionChangedListener.run();
    }

    public void reset() {
        decisionNumber = 0;
        pendingAction = null;
        pendingActionChangedListener.run();
        pendingChooseActionFlow = null;
        pendingPassPriorityFlow = null;
    }
}
