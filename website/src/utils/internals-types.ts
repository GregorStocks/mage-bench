export interface InternalsPlayerRecord {
  key: string;
  modelId?: string;
  billing?: 'api' | 'subscription';
  modelName: string;
  won: boolean;
  timedOut: boolean;
  costUsd: number | null;
  promptTokens: number;
  completionTokens: number;
  cachedTokens: number;
  reasoningTokens: number;
  toolCallsOk: number;
  toolCallsFailed: number;
  thinkingTimeSecs: number;
  responses: number;
  timeouts: number;
  otherErrors: number;
  contextResets: number;
  latencyP50: number | null;
}

export interface InternalsGameRecord {
  id: string;
  ts: string;
  epoch: number;
  format: string;
  players: InternalsPlayerRecord[];
}

export interface InternalsTrendData {
  generatedAt?: string;
  games: InternalsGameRecord[];
}

export interface ModelStatsEpochBucket {
  gamesPlayed: number;
  wins: number;
  timerTimeoutLosses: number;
  totalCostUsd: number;
  apiCostSamples?: number;
  subscriptionGames?: number;
  totalToolCallsOk: number;
  totalToolCallsFailed: number;
  totalThinkingTimeSecs: number;
  totalPromptTokens: number;
  totalCompletionTokens: number;
  totalCachedTokens?: number;
  totalReasoningTokens?: number;
  successfulResponses: number;
  contextResets: number;
  latencySamples?: number;
  latencyP50?: number;
  latencyP95?: number;
  errors: Record<string, number>;
}

export interface ModelStatsModel {
  modelId: string;
  competitorKey?: string;
  modelName: string;
  provider: string;
  reasoningEffort?: string;
  epochs: Record<string, ModelStatsEpochBucket>;
}

export interface ModelStatsData {
  generatedAt?: string;
  models: Record<string, ModelStatsModel>;
}

export interface BlunderRun {
  gameId: string;
  ts: string;
  version: number;
  model: string;
  decisionsAnalyzed: number;
  promptTokens: number;
  completionTokens: number;
  cachedTokens: number;
  costUsd: number;
}

export interface BlunderInternalsData {
  generatedAt?: string;
  runs: BlunderRun[];
}

export interface GoldenTestScenario {
  name: string;
  snapshots: number;
  turns: number;
}
