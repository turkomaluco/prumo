export type Bar = {
  t: number;
  time?: string;
  o: number;
  h: number;
  l: number;
  c: number;
  v: number;
};

export type DataSourceKind = "real" | "synthetic";

export type MarketVenue = "B3" | "US" | "CRYPTO" | "FX" | "SINTETICO" | "OUTRO";

export type DatasetMeta = {
  id: string;
  symbol: string;
  market: MarketVenue;
  timeframe: string;
  source: DataSourceKind;
  provider: string;
  currency: string;
  /** Prefixo (16 hex) do SHA-256 do dataset canônico. */
  hash: string;
  /** SHA-256 completo (64 hex) do dataset canônico. */
  sha256: string;
  fromDate: string;
  toDate: string;
  barCount: number;
  warnings: string[];
};

export type MarketDataset = {
  meta: DatasetMeta;
  bars: Bar[];
};

export type Side = "compra" | "venda";

export type Swing = {
  i: number;
  price: number;
  kind: "alta" | "baixa";
};

export type Zone = {
  price: number;
  low: number;
  high: number;
  touches: number;
  role: "suporte" | "resistência" | "eixo";
};

export type CandleHit = {
  i: number;
  name: string;
  bias: "alta" | "baixa" | "neutro";
  note: string;
};

export type PatternHit = {
  name: string;
  bias: "alta" | "baixa";
  from: number;
  to: number;
  status: "em formação" | "rompido" | "falhou";
  note: string;
  neck: number | null;
  points: { i: number; price: number }[];
};

export type Trendline = {
  kind: "suporte dinâmico" | "resistência dinâmica";
  i1: number;
  p1: number;
  i2: number;
  p2: number;
};

/** Leitura aprofundada do RSI (Wilder 14), sempre contextual — nunca sinal isolado. */
export type RsiReading = {
  value: number | null;
  /** RSI de período curto (7) — mais ruído; só contexto. */
  valueFast: number | null;
  /** Zona clássica. */
  zone: "sobrevenda" | "neutro-baixo" | "neutro" | "neutro-alto" | "sobrecompra" | "indisponível";
  /** Inclinação recente do RSI (últimas ~5 barras). */
  slope: "subindo" | "caindo" | "plano" | "indisponível";
  /** Regime de tendência do RSI (faixas 40–80 / 20–60 à la Wilder em tendência). */
  regime: "tendência de alta" | "tendência de baixa" | "oscilação" | "indisponível";
  /** Divergência preço vs RSI nos últimos giros (regras mais rigorosas). */
  divergence: "alta" | "baixa" | "nenhuma" | "indisponível";
  /** Como o RSI se relaciona com a estrutura atual. */
  contextNote: string;
  /** Limite pedagógico (o que o RSI não faz). */
  limitNote: string;
  series: (number | null)[];
  seriesFast: (number | null)[];
};

export type Analysis = {
  trend: "alta" | "baixa" | "lateral";
  trendNote: string;
  atr: number;
  last: number;
  rsi: number | null;
  rsiReading: RsiReading;
  sma20: number | null;
  sma50: number | null;
  volumeRatio: number;
  swings: Swing[];
  zones: Zone[];
  candles: CandleHit[];
  patterns: PatternHit[];
  trendline: Trendline | null;
  sma20Series: (number | null)[];
  barLabel: string;
  context: string;
  tide: string;
  agreement: number;
  lines: string[];
};

export type Scene = {
  id: string;
  title: string;
  market: string;
  school: string;
  summary: string;
  lesson: string;
  decisionAt: number;
  bars: Bar[];
};

export type Mindset =
  | "Posso perder e o plano continua válido"
  | "Preciso que este dê certo"
  | "Estou antecipando sem fechar a barra";

export type JournalEntry = {
  id: string;
  sceneId: string;
  sceneTitle: string;
  side: Side | "fora";
  mindset: Mindset | "sem entrada";
  entry: number | null;
  stop: number | null;
  target: number | null;
  r: number | null;
  outcome: "alvo" | "stop" | "tempo" | "fora" | "sem caminho";
  riskPct: number;
  at: number;
};

export type StrategyId =
  | "trend_pullback"
  | "breakout_structure"
  | "mean_reversion_rsi"
  | "ia_logistic_pattern";

export type StrategyParams = {
  strategyId: StrategyId;
  atrStopMult: number;
  payoffR: number;
  maxBars: number;
  rsiLow: number;
  rsiHigh: number;
  minVolumeRatio: number;
  iaProbThreshold: number;
};

export type CostModel = {
  commissionFixed: number;
  feePct: number;
  slippagePct: number;
  multiplier: number;
  /** Lote mínimo negociável (B3 lote padrão = 100; fracionário = 1). Padrão 1. */
  lotSize?: number;
  /** Nocional máximo / patrimônio (1 = sem alavancagem). Padrão 1. */
  maxLeverage?: number;
  /** Máx. % do volume médio de 20 barras que a ordem pode representar. 0 desativa. Padrão 10. */
  maxVolumeParticipationPct?: number;
  /** Custo anualizado (%) de aluguel de ativo nas vendas a descoberto. Padrão 2. */
  shortBorrowPctYear?: number;
  /** Futuros (WIN/WDO): taxas por CONTRATO e por lado (R$), somadas ao custo de cada operação. Padrão 0 (não validado). */
  perContractFee?: number;
  /** Instrumento é contrato futuro: não há aluguel de ativo e o teto de alavancagem por nocional não se aplica. */
  isFuture?: boolean;
  /** Margem (R$) exigida por contrato; limita a quantidade a floor(patrimônio / margem). 0/ausente = sem teto. */
  marginPerContract?: number;
};

export type BacktestTrade = {
  id: number;
  side: Side;
  signalBar: number;
  entryBar: number;
  exitBar: number;
  entryTime: string;
  exitTime: string;
  entryPrice: number;
  exitPrice: number;
  stop: number;
  target: number;
  shares: number;
  grossPnl: number;
  costs: number;
  netPnl: number;
  rMultiple: number;
  /** Custo de aluguel (venda a descoberto), já incluído em `costs`. */
  borrowCost?: number;
  outcome: "alvo" | "stop" | "tempo" | "fim_serie";
  reason: string;
  iaProbability?: number;
};

export type EquityPoint = {
  bar: number;
  time: string;
  equity: number;
  drawdownPct: number;
};

export type PerformanceMetrics = {
  totalTrades: number;
  wins: number;
  losses: number;
  winRatePct: number;
  netReturnPct: number;
  netProfit: number;
  maxDrawdownPct: number;
  sharpeRatio: number;
  sortinoRatio: number;
  calmarRatio: number;
  profitFactor: number;
  expectancyR: number;
  avgWinR: number;
  avgLossR: number;
  maxConsecutiveLosses: number;
  exposurePct: number;
  buyAndHoldReturnPct: number;
  excessVsBuyHoldPct: number;
  cagrPct: number;
  periodsPerYear: number;
};

export type SizingCaps = {
  leverage: number;
  volume: number;
  lot: number;
  skippedNoSize: number;
};

export type BacktestResult = {
  engineVersion: string;
  configHash: string;
  sizingCaps: SizingCaps;
  datasetMeta: DatasetMeta;
  params: StrategyParams;
  costs: CostModel;
  initialCapital: number;
  finalCapital: number;
  metrics: PerformanceMetrics;
  trades: BacktestTrade[];
  equityCurve: EquityPoint[];
  windowLabel: string;
};

export type WalkForwardFold = {
  fold: number;
  trainRange: [number, number];
  testRange: [number, number];
  trainDates: [string, string];
  testDates: [string, string];
  chosenParams: StrategyParams;
  /** Barras de embargo entre fim do treino e início do teste. */
  embargoBars: number;
  /** Para a estratégia IA: o modelo da fold passou no gate interno. */
  iaGatePassed?: boolean;
  inSampleMetrics: PerformanceMetrics;
  outOfSampleMetrics: PerformanceMetrics;
  oosTrades: BacktestTrade[];
};

export type SkippedFold = {
  fold: number;
  testDates: [string, string];
  reason: string;
};

export type OverfitDiagnostics = {
  isToOosSharpeRatio: number;
  isToOosExpectancyRetention: number;
  neighborhoodStabilityPct: number;
  permutationPValue: number;
  trialsCount: number;
  /** Sharpe OOS anualizado menos o Sharpe esperado (SR0) do melhor de N tentativas. */
  deflatedSharpeEstimate: number;
  /** Probabilidade DSR (Bailey & López de Prado): P(Sharpe verdadeiro > SR0). */
  deflatedSharpeProbability: number;
  /** IC 95% (bootstrap em blocos) do Sharpe OOS anualizado. */
  oosSharpeCI95: [number, number];
  /** IC 95% (bootstrap) da expectativa OOS em R. */
  oosExpectancyCI95: [number, number];
  foldsRequested: number;
  foldsExecuted: number;
  foldsSkipped: number;
  permutationsRun: number;
  nullModel: string;
  verdict: "APROVADO_PARA_PESQUISA" | "REPROVADO_OVERFITTING" | "AMOSTRA_INSUFICIENTE";
  reasons: string[];
};

export type WalkForwardReport = {
  datasetMeta: DatasetMeta;
  folds: WalkForwardFold[];
  aggregateOosMetrics: PerformanceMetrics;
  aggregateOosEquity: EquityPoint[];
  aggregateOosTrades: BacktestTrade[];
  skippedFolds: SkippedFold[];
  diagnostics: OverfitDiagnostics;
  engineVersion: string;
  configHash: string;
  seed: number;
  generatedAt: string;
};

export type PatternFeatureVector = {
  ret1: number;
  ret3: number;
  ret5: number;
  atrPct: number;
  rsiNorm: number;
  distSma20Pct: number;
  smaSlopePct: number;
  volumeRatio: number;
  bodyRatio: number;
  upperWickRatio: number;
  lowerWickRatio: number;
  swingPosNorm: number;
};

export type IALogisticHead = {
  label: "alta" | "baixa";
  weights: number[];
  bias: number;
  accuracy: number;
  baselineAccuracy: number;
  brierScore: number;
  baselineBrier: number;
  /** Estatística t pareada da melhora de Brier sobre o baseline (positivo = modelo melhor). */
  brierTStat: number;
  /** Erro de calibração esperado (ECE, 5 faixas) no teste OOS: 0 = perfeitamente calibrado. */
  calibrationError?: number;
  passedGate: boolean;
  gateReason: string;
};

export type IAPatternEvaluation = {
  modelType: string;
  trainSamples: number;
  testSamples: number;
  /** Métricas do cabeçote "alta" (compatibilidade). */
  accuracy: number;
  brierScore: number;
  baselineAccuracy: number;
  baselineBrier: number;
  edgeOverBaseline: number;
  featureImportance: { name: string; weight: number }[];
  weights: number[];
  bias: number;
  means: number[];
  stds: number[];
  /** Verdadeiro se ao menos um cabeçote (alta ou baixa) passou no gate OOS. */
  passedGate: boolean;
  gateReason: string;
  up: IALogisticHead;
  down: IALogisticHead;
  horizonBars: number;
  labelAtrMult: number;
  /** Último índice de barra usado no treino do modelo. */
  trainEndBar: number;
  /** Primeiro índice de barra do conjunto de validação OOS interno (-1 se não treinou). */
  testStartBar: number;
};

/** Sinal individual de uma escola ou estratégia. */
export type SignalFactor = {
  source: string;
  bias: "alta" | "baixa" | "neutro";
  weight: number;
  detail: string;
};

/** Multiplicadores de peso por família de sinais (1 = padrão). */
export type SchoolWeights = {
  estrutura: number;
  figura: number;
  vela: number;
  zona: number;
  volume: number;
  rsi: number;
  estrategia: number;
};

export const DEFAULT_SCHOOL_WEIGHTS: SchoolWeights = {
  estrutura: 1,
  figura: 1,
  vela: 1,
  zona: 1,
  volume: 1,
  rsi: 1,
  estrategia: 1,
};

/** Modo do scanner: só métodos clássicos dos livros, ou clássico + estratégias do Lab. */
export type ScanMode = "classico" | "classico_lab";

/** Alerta registrado pelo scanner em uma sessão. */
export type ScanAlert = {
  id: string;
  at: number;
  sceneId: string;
  sceneTitle: string;
  barIndex: number;
  side: Side;
  score: number;
  minProbability: number;
  entryPrice: number;
  stop: number | null;
  target: number | null;
  factors: SignalFactor[];
  summary: string;
  /** true se ainda aguardava confirmação da barra seguinte no momento do registro. */
  pendingConfirm: boolean;
  /** Resultado da confirmação (se aplicável). */
  confirmed: boolean | null;
};

/** Resultado do scanner de confluência em tempo real. */
export type ConfluenceScan = {
  /** Há entrada sugerida neste momento? Só true com combinação forte. */
  hasEntry: boolean;
  side: Side | null;
  /** Score 0–100 de confluência (heurístico, não probabilidade calibrada). */
  score: number;
  /** Probabilidade mínima conservadora estimada (0–1), com forte desconto. */
  minProbability: number;
  factors: SignalFactor[];
  /** Resumo em linguagem natural. */
  summary: string;
  /** Motivos que bloqueiam entrada (se houver). */
  blockers: string[];
  entryPrice: number;
  stop: number | null;
  target: number | null;
  atr: number;
  /** Score bruto antes do limiar (útil para histórico). */
  scoreAlta: number;
  scoreBaixa: number;
};

/** Opções do scanner. */
export type ScanOptions = {
  minScore?: number;
  payoffR?: number;
  mode?: ScanMode;
  weights?: Partial<SchoolWeights>;
  /** Se true, hasEntry só fica true após a barra atual confirmar o viés (já fechada a favor). */
  requireBarConfirm?: boolean;
};
