export type School = {
  id: string;
  title: string;
  source: string;
  lead: string;
  items: { name: string; watch: string; limit: string }[];
};

export const SCHOOLS: School[] = [
  {
    id: "estrutura",
    title: "Estrutura e indicadores",
    source: "Tradição de Murphy e de Edwards & Magee",
    lead: "O preço deixa uma geografia: tendência, nível, volume e média. Tudo isso descreve o que já aconteceu.",
    items: [
      {
        name: "Tendência por topos e fundos",
        watch: "Alta é topo e fundo mais altos. Baixa é o contrário. Um giro isolado não vira o regime.",
        limit: "A definição olha para trás. O próximo giro pode ser o primeiro de uma virada.",
      },
      {
        name: "Suporte e resistência",
        watch: "Zonas em que o preço girou mais de uma vez. Quanto mais toques, mais olhos estão ali — até o nível ceder.",
        limit: "Nível não é parede. É memória de negócio, e memória quebra.",
      },
      {
        name: "Linha de tendência",
        watch: "Dois fundos ascendentes ou dois topos descendentes. A linha só existe enquanto o preço a respeita no fechamento.",
        limit: "Dá para desenhar linha em qualquer gráfico. Sem o segundo toque, é chute.",
      },
      {
        name: "Volume",
        watch: "Rompimento com volume acima da média recente pesa mais do que rompimento magro.",
        limit: "Volume confirma interesse. Não escolhe a direção do dia seguinte.",
      },
      {
        name: "Médias e RSI",
        watch:
          "Média curta contra média longa mostra a maré. No RSI (Wilder 14): zona (30/70), inclinação, regime em tendência (alto ~40–80 ou baixo ~20–60) e divergência preço×RSI. Extremo em tendência forte é comum; divergência é pista até a estrutura confirmar.",
        limit:
          "Indicador atrasa o preço. RSI extremo não inverte o gráfico; divergência não é ordem. Usar médias e RSI como oráculo empilha atraso e falsa precisão.",
      },
    ],
  },
  {
    id: "figuras",
    title: "Figuras gráficas",
    source: "Tradição de Edwards & Magee e do catálogo de Bulkowski",
    lead: "Figuras são compressões e testes de extremo com nome. O nome não opera. A regra de rompimento opera a leitura.",
    items: [
      {
        name: "Topo duplo e fundo duplo",
        watch: "Dois extremos na mesma faixa e um eixo no meio. O estado muda quando o fechamento perde esse eixo.",
        limit: "Acertar o desenho no olho, sem regra de invalidação, infla a memória dos acertos.",
      },
      {
        name: "Ombro-cabeça-ombro",
        watch: "Cabeça destacada, ombros na mesma vizinhança, neckline ligando os vales ou picos internos.",
        limit: "A projeção da altura é referência clássica, não destino.",
      },
      {
        name: "Triângulos",
        watch: "Ascendente, descendente ou simétrico: o intervalo aperta. O lado útil é o do fechamento fora da borda.",
        limit: "Triângulo simétrico não tem lado ‘certo’ antes do rompimento.",
      },
      {
        name: "Bandeira e flâmula",
        watch: "Impulso íngreme e pausa que devolve pouco. Continuação é o fechamento a favor do impulso.",
        limit: "Se a pausa devolve mais da metade, o nome bandeira já não cabe.",
      },
      {
        name: "Cunhas",
        watch: "As duas bordas andam para o mesmo lado e convergem. A cunha que sobe tem viés clássico de baixa, e a que cai, de alta.",
        limit: "Contra uma tendência forte, a cunha falha o bastante para não ser tratada como certeza.",
      },
    ],
  },
  {
    id: "velas",
    title: "Velas",
    source: "Tradição de Nison e das contagens de Bulkowski",
    lead: "Cada vela é um confronto entre abertura e fechamento, com as sombras mostrando até onde o preço foi rejeitado.",
    items: [
      {
        name: "Doji",
        watch: "Corpo mínimo. Equilíbrio. Ganha significado em suporte, resistência ou depois de uma perna longa.",
        limit: "Doji no meio de um range é ruído com nome.",
      },
      {
        name: "Martelo e enforcado",
        watch: "Sombra inferior longa. Martelo vem depois de queda; enforcado, depois de alta. O lugar troca o viés.",
        limit: "Sem a barra seguinte, a sombra é só uma visita a um preço.",
      },
      {
        name: "Estrela cadente",
        watch: "Sombra superior longa depois de avanço. Rejeição de máximas.",
        limit: "No meio de uma tendência de alta saudável, muitas estrelas são só pausa.",
      },
      {
        name: "Engolfo",
        watch: "O corpo atual cobre o corpo anterior e fecha no sentido oposto.",
        limit: "Engolfo longe de nível é barra larga. Localização é que dá contexto.",
      },
      {
        name: "Estrela da manhã e da tarde",
        watch: "Três barras: impulso, pausa pequena, e recuperação além do meio da primeira.",
        limit: "É um sinal de reversão local, não um mapa do trimestre.",
      },
      {
        name: "Três soldados e três corvos",
        watch: "Três corpos seguidos a favor, com fechamentos avançando.",
        limit: "No fim de uma perna já esticada, a terceira barra pode ser climax, não convite.",
      },
    ],
  },
  {
    id: "preco",
    title: "Preço barra a barra",
    source: "Tradição de Brooks e de Grimes",
    lead: "Sem indicador na frente: corpo, sombra, dentro/fora, e se o rompimento ficou lá.",
    items: [
      {
        name: "Barra de tendência",
        watch: "Corpo grande fechando perto da extrema. Mostra controle daquele período.",
        limit: "Uma barra não define a maré. A sequência define.",
      },
      {
        name: "Inside e outside",
        watch: "Inside é pausa dentro da barra anterior. Outside é expansão que cobre a anterior — decisão ou armadilha.",
        limit: "Operar toda inside bar é transformar pausa em compulsão.",
      },
      {
        name: "Rompimento falho",
        watch: "Fechou fora do range e voltou para dentro. Quem entrou na ‘força’ está preso.",
        limit: "Falha de uma barra pode ser só atraso. Olhe se o retorno fecha de volta.",
      },
      {
        name: "Onde haveria vantagem",
        watch: "Grimes pede medida: regra fixa, amostra, taxa de acerto, tamanho do ganho e da perda. Um gráfico bonito é n=1.",
        limit: "Esta mesa não importa tabela de livro nem finge que a cena didática é o mercado.",
      },
    ],
  },
  {
    id: "risco",
    title: "Risco e processo",
    source: "Tradição de Elder e de Douglas",
    lead: "A leitura mantém a pessoa no jogo só se a perda de uma ideia for pequena e se uma amostra não for tratada como identidade.",
    items: [
      {
        name: "Risco por operação",
        watch: "Elder popularizou um teto perto de 2% do capital por ideia. Aqui o padrão é 1%, e dá para subir. Tamanho sai da distância até o stop.",
        limit: "Arriscar pouco não cria vantagem. Só impede que uma sequência normal acabe a conta.",
      },
      {
        name: "Múltiplo de R",
        watch: "Perda planejada é 1R. Alvo em 2R significa ganhar o dobro do que se aceitou perder — se o stop for honesto.",
        limit: "Alvo largo com stop escondido no desejo não é 2R. É conta errada.",
      },
      {
        name: "Tela maior e tela menor",
        watch: "A maré (médias) filtra a direção. A barra e o nível escolhem o momento. Operar contra a maré exige motivo melhor do que tédio.",
        limit: "Filtro demais e você não opera nunca. Filtro de menos e você opera tudo.",
      },
      {
        name: "Pensar em amostra",
        watch: "Douglas: o trabalho é executar a regra, não acertar este trade. Hesitar e sair cedo são o mesmo medo com dois nomes.",
        limit: "Aceitar a perda não justifica uma regra que você nunca mediu.",
      },
    ],
  },
];
