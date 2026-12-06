import { barsFromAnchors, randomWalk, setBar } from "./series.ts";
import type { Scene } from "./types.ts";

function make(
  partial: Omit<Scene, "bars"> & { anchors: { i: number; p: number }[]; seed: number; vol?: number },
  paint?: (bars: Scene["bars"]) => void,
): Scene {
  const bars = barsFromAnchors(partial.anchors, partial.seed, partial.vol ?? 0.28);
  paint?.(bars);
  return {
    id: partial.id,
    title: partial.title,
    market: partial.market,
    school: partial.school,
    summary: partial.summary,
    lesson: partial.lesson,
    decisionAt: partial.decisionAt,
    bars,
  };
}

export function buildScenes(): Scene[] {
  return [
    make(
      {
        id: "bandeira",
        title: "Bandeira depois do impulso",
        market: "Linha Norte",
        school: "Figuras",
        summary: "Impulso, pausa rasa, e o que acontece quando a pausa acaba.",
        lesson:
          "Edwards e Magee tratam a bandeira como continuação: o movimento forte, uma correção curta que não devolve metade, e só então o fechamento a favor. Antecipar a pausa é outro trade.",
        decisionAt: 52,
        seed: 11,
        vol: 0.22,
        anchors: [
          { i: 0, p: 100 },
          { i: 18, p: 101 },
          { i: 30, p: 118 },
          { i: 46, p: 112 },
          { i: 62, p: 126 },
          { i: 88, p: 124 },
        ],
      },
    ),
    make(
      {
        id: "oco",
        title: "Ombro, cabeça, ombro",
        market: "Serra Velha",
        school: "Figuras",
        summary: "Três topos, o do meio mais alto, e uma neckline.",
        lesson:
          "A figura só muda de hipótese para leitura rompida quando o fechamento perde a neckline. Antes disso é geometria. A altura da cabeça não é meta obrigatória.",
        decisionAt: 76,
        seed: 23,
        vol: 0.2,
        anchors: [
          { i: 0, p: 100 },
          { i: 12, p: 108 },
          { i: 24, p: 101 },
          { i: 40, p: 120 },
          { i: 54, p: 102 },
          { i: 68, p: 109 },
          { i: 74, p: 107 },
          { i: 92, p: 90 },
        ],
      },
    ),
    make(
      {
        id: "topo",
        title: "Topo duplo confirmado",
        market: "Porto Ímpar",
        school: "Figuras",
        summary: "Dois topos na mesma faixa e o vale entre eles.",
        lesson:
          "Bulkowski mediu figuras em cima de regras de rompimento, não de ‘parece um M’. Aqui o eixo é o vale. Vender no segundo topo, antes do eixo, é antecipação.",
        decisionAt: 58,
        seed: 31,
        vol: 0.2,
        anchors: [
          { i: 0, p: 100 },
          { i: 16, p: 114 },
          { i: 32, p: 104 },
          { i: 50, p: 113.2 },
          { i: 58, p: 110 },
          { i: 78, p: 96 },
          { i: 96, p: 98 },
        ],
      },
    ),
    make(
      {
        id: "topo-falha",
        title: "Topo duplo que falha",
        market: "Porto Ímpar",
        school: "Preço",
        summary: "O mesmo desenho, com o segundo topo sendo engolido.",
        lesson:
          "Grimes separa padrão de vantagem. Um topo duplo que fecha acima dos dois picos invalidou a reversão. A leitura certa muda com a barra — insistir no desenho antigo é teimosia.",
        decisionAt: 60,
        seed: 37,
        vol: 0.22,
        anchors: [
          { i: 0, p: 100 },
          { i: 16, p: 112 },
          { i: 30, p: 104 },
          { i: 46, p: 111.4 },
          { i: 58, p: 106.2 },
          { i: 78, p: 122 },
          { i: 96, p: 119 },
        ],
      },
    ),
    make(
      {
        id: "fundo",
        title: "Fundo duplo",
        market: "Baía Clara",
        school: "Figuras",
        summary: "Dois fundos na mesma faixa e o pico entre eles.",
        lesson:
          "O espelho do topo duplo. Comprar o segundo fundo sem o fechamento acima do pico do meio é apostar na figura, não na confirmação.",
        decisionAt: 56,
        seed: 41,
        vol: 0.2,
        anchors: [
          { i: 0, p: 112 },
          { i: 14, p: 98 },
          { i: 30, p: 108 },
          { i: 48, p: 97.6 },
          { i: 56, p: 101 },
          { i: 76, p: 116 },
          { i: 94, p: 114 },
        ],
      },
    ),
    make(
      {
        id: "triangulo",
        title: "Triângulo ascendente",
        market: "Alto da Serra",
        school: "Estrutura",
        summary: "Teto plano, fundos cada vez mais altos.",
        lesson:
          "Murphy lê compressão contra uma resistência. O teto repetido é oferta. Os fundos mais altos são demanda subindo. Quem vence aparece no fechamento, não no desejo.",
        decisionAt: 64,
        seed: 53,
        vol: 0.18,
        anchors: [
          { i: 0, p: 100 },
          { i: 10, p: 112 },
          { i: 22, p: 104 },
          { i: 34, p: 112.3 },
          { i: 46, p: 107 },
          { i: 58, p: 112.1 },
          { i: 64, p: 110 },
          { i: 82, p: 121 },
          { i: 98, p: 119 },
        ],
      },
    ),
    make(
      {
        id: "manha",
        title: "Estrela da manhã no suporte",
        market: "Fornalha",
        school: "Velas",
        summary: "Queda, pausa, e uma alta que recupera o meio da barra anterior.",
        lesson:
          "Nison lê a vela como um confronto entre quem compra e quem vende naquele período. A estrela da manhã são três tempos. O suporte só importa se o preço já reagiu ali antes.",
        decisionAt: 72,
        seed: 61,
        vol: 0.24,
        anchors: [
          { i: 0, p: 118 },
          { i: 20, p: 110 },
          { i: 40, p: 104 },
          { i: 62, p: 97 },
          { i: 72, p: 99 },
          { i: 88, p: 110 },
          { i: 104, p: 108 },
        ],
      },
      (bars) => {
        setBar(bars, 70, 100.4, 96.2, 100.6, 95.6, 1.5);
        setBar(bars, 71, 96.4, 97.1, 97.6, 95.8, 0.8);
        setBar(bars, 72, 96.6, 99.4, 99.8, 96.2, 1.9);
      },
    ),
    make(
      {
        id: "martelo",
        title: "Martelo depois da queda",
        market: "Fornalha",
        school: "Velas",
        summary: "Sombra inferior longa onde o preço já tinha encontrado compra.",
        lesson:
          "Martelo é rejeição de mínimas, não um botão de compra. A tradição pede contexto de queda e, de preferência, uma barra seguinte que não devolva a sombra.",
        decisionAt: 64,
        seed: 67,
        vol: 0.22,
        anchors: [
          { i: 0, p: 120 },
          { i: 24, p: 108 },
          { i: 48, p: 100 },
          { i: 64, p: 97 },
          { i: 86, p: 108 },
          { i: 100, p: 106 },
        ],
      },
      (bars) => {
        setBar(bars, 64, 99.2, 98.4, 99.6, 94.2, 2);
      },
    ),
    make(
      {
        id: "engolfo",
        title: "Engolfo de baixa na resistência",
        market: "Mirante",
        school: "Velas",
        summary: "Uma barra de baixa cobre o corpo da alta anterior, num topo já visitado.",
        lesson:
          "Engolfo mostra quem ficou com o período. Na resistência repetida ele pesa mais do que no meio do nada. Ainda é uma barra, não uma carreira de acertos.",
        decisionAt: 70,
        seed: 71,
        vol: 0.22,
        anchors: [
          { i: 0, p: 100 },
          { i: 18, p: 112 },
          { i: 36, p: 106 },
          { i: 54, p: 113 },
          { i: 70, p: 111 },
          { i: 88, p: 101 },
          { i: 100, p: 103 },
        ],
      },
      (bars) => {
        setBar(bars, 69, 110.2, 113.4, 113.6, 110, 1.3);
        setBar(bars, 70, 113.8, 109.6, 114.2, 109.2, 2.1);
      },
    ),
    make(
      {
        id: "armadilha",
        title: "Rompimento que volta",
        market: "Canal Raso",
        school: "Preço",
        summary: "O preço fecha fora do range e, nas barras seguintes, volta para dentro.",
        lesson:
          "Brooks lê a barra, não a esperança do rompimento. Fechar fora e voltar é armadilha: quem comprou a ‘força’ ficou do lado errado. A leitura de preço puro mora nesse retorno.",
        decisionAt: 62,
        seed: 83,
        vol: 0.2,
        anchors: [
          { i: 0, p: 100 },
          { i: 14, p: 106 },
          { i: 28, p: 101 },
          { i: 42, p: 106.2 },
          { i: 56, p: 102 },
          { i: 62, p: 108.4 },
          { i: 74, p: 103 },
          { i: 96, p: 100 },
        ],
      },
    ),
    make(
      {
        id: "cunha",
        title: "Cunha descendente",
        market: "Ladeira",
        school: "Estrutura",
        summary: "Topos e fundos caindo, com o intervalo cada vez menor.",
        lesson:
          "A cunha descendente é compressão a favor de uma reversão clássica para cima. Enquanto as duas bordas seguram, é desenho. O fechamento acima da borda superior é que muda o estado.",
        decisionAt: 74,
        seed: 97,
        vol: 0.18,
        anchors: [
          { i: 0, p: 120 },
          { i: 12, p: 112 },
          { i: 24, p: 116 },
          { i: 36, p: 108 },
          { i: 48, p: 111 },
          { i: 60, p: 105 },
          { i: 70, p: 107 },
          { i: 88, p: 116 },
          { i: 102, p: 114 },
        ],
      },
    ),
  ];
}

export const SCENES = buildScenes();

export function noiseScene(seed: number): Scene {
  return {
    id: `ruido-${seed}`,
    title: "Ruído sem figura prometida",
    market: "Mercado qualquer",
    school: "Preço",
    summary: "Um caminho aleatório. A mesa lê o que houver — inclusive o vazio.",
    lesson:
      "Se a ferramenta só ‘enxerga’ oportunidade, ela está vendendo história. Num caminho sem desenho didático, a resposta honesta muitas vezes é: lateral, sem figura, ficar de fora.",
    decisionAt: 70,
    bars: randomWalk(seed, 104),
  };
}
