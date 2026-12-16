'use strict';
/* T.U.P.Ã. · HUD do dock 5.2 (iPhone 11 deitado)
   Servidor: /api/events (estado e falas), /api/hud/config, /api/casa, /api/printer, /api/printer/pausa,
   /api/arm, /api/persona, /api/voice, /api/stop, /api/audio/<id>.mp3, /api/camera/frame, /camera/pi.mjpg */
(function () {
  const $ = (id) => document.getElementById(id);
  const raiz = document.documentElement;
  const parametros = new URLSearchParams(location.search);
  const PREVIA = parametros.has('previa');

  const CORES = {
    TUPA: '#ffb627', JARVIS: '#00f0ff', FRIDAY: '#ff7b00', GIDEON: '#ffd000',
    TARS: '#00ff88', HAL9000: '#ff1e38', C3PO: '#ffcc00', R2D2: '#2b7cff',
  };
  const ROTULOS_PERSONA = {
    TUPA: 'TUPÃ', JARVIS: 'JARVIS', FRIDAY: 'FRIDAY', GIDEON: 'GIDEON',
    TARS: 'TARS', HAL9000: 'HAL 9000', C3PO: 'C-3PO', R2D2: 'R2-D2',
  };
  const SILENCIO = 'data:audio/wav;base64,UklGRigAAABXQVZFZm10IBIAAAABAAEARKwAAIhYAQACABAAAABkYXRhAgAAAAEA';
  const GIF_VAZIO = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7';

  const estado = {
    personas: {},
    ordemPersonas: [],
    gestos: [],
    personaId: '',
    audioLiberado: false,
    falando: false,
    aba: 'casa',
    casa: {},
    impressora: null,
    telaImpressora: false,
    alertaDispensado: '',
    tique: 0,
  };

  // ------------------------------------------------------------------ utilidades
  async function chamar(caminho, opcoes) {
    const resposta = await fetch(caminho, Object.assign({ cache: 'no-store', credentials: 'same-origin' }, opcoes || {}));
    if (resposta.status === 401) {
      avisar('Sessão expirada. Abrindo o pareamento…', 'erro', 4000);
      if (!estado.indoParear) {
        estado.indoParear = true;
        setTimeout(() => location.replace('/'), 1500);
      }
      throw new Error('401');
    }
    return resposta;
  }

  async function lerJson(caminho) {
    const resposta = await chamar(caminho);
    if (!resposta.ok) throw new Error('HTTP ' + resposta.status);
    return resposta.json();
  }

  async function enviarJson(caminho, corpo) {
    const resposta = await chamar(caminho, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(corpo || {}),
    });
    let dados = {};
    try {
      dados = await resposta.json();
    } catch (e) {
      dados = {};
    }
    if (!resposta.ok && dados.ok === undefined) dados.ok = false;
    return dados;
  }

  function escrever(id, valor) {
    const elemento = $(id);
    const texto = valor === null || valor === undefined ? '' : String(valor);
    if (elemento && elemento.textContent !== texto) elemento.textContent = texto;
  }

  let timerAviso = null;
  function avisar(mensagem, tipo, duracao) {
    const elemento = $('aviso');
    elemento.textContent = mensagem;
    elemento.className = 'aviso visivel ' + (tipo || '');
    clearTimeout(timerAviso);
    timerAviso = setTimeout(() => {
      elemento.className = 'aviso';
    }, duracao || 3200);
  }

  function vazio(valor) {
    return valor === null || valor === undefined;
  }

  function numero(valor, casas) {
    if (vazio(valor)) return '--';
    return Number(valor).toFixed(casas || 0).replace('.', ',');
  }

  function duracao(segundos) {
    const minutos = Math.floor(segundos / 60);
    const horas = Math.floor(minutos / 60);
    if (!horas) return minutos + ' min';
    return horas + 'h ' + String(minutos % 60).padStart(2, '0') + 'min';
  }

  function temperatura(par) {
    if (!par || vazio(par[0])) return '--';
    const alvo = !vazio(par[1]) && par[1] > 0 ? ' / ' + Math.round(par[1]) + '°' : '';
    return Math.round(par[0]) + '°' + alvo;
  }

  function rgbDe(hex) {
    const n = parseInt(hex.replace('#', ''), 16);
    return ((n >> 16) & 255) + ', ' + ((n >> 8) & 255) + ', ' + (n & 255);
  }

  function erroDeAcesso(erro) {
    return erro && erro.message === '401';
  }

  // Toque curto e toque longo, sem disparar os dois.
  function tocarOuSegurar(elemento, aoTocar, aoSegurar) {
    let timer = null;
    let ativo = false;
    let segurou = false;
    const cancelar = () => {
      ativo = false;
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
    };
    elemento.addEventListener('pointerdown', () => {
      ativo = true;
      segurou = false;
      if (aoSegurar) {
        timer = setTimeout(() => {
          timer = null;
          segurou = true;
          aoSegurar();
        }, 550);
      }
    });
    elemento.addEventListener('pointerup', () => {
      if (!ativo) return;
      const foiToque = !segurou;
      cancelar();
      if (foiToque) aoTocar();
    });
    elemento.addEventListener('pointercancel', cancelar);
    elemento.addEventListener('pointerleave', cancelar);
    elemento.addEventListener('contextmenu', (evento) => evento.preventDefault());
  }

  // ------------------------------------------------------------------ relógio e conexão
  function atualizarRelogio() {
    const agora = new Date();
    escrever('relogio', String(agora.getHours()).padStart(2, '0') + ':' + String(agora.getMinutes()).padStart(2, '0'));
  }

  function marcarConexao(ok) {
    $('conexao').className = 'conexao ' + (ok ? 'ok' : 'erro');
  }

  // ------------------------------------------------------------------ personalidades
  function renderPersonas() {
    const barra = $('personas');
    barra.innerHTML = '';
    estado.ordemPersonas.forEach((id) => {
      const persona = estado.personas[id] || {};
      const botao = document.createElement('button');
      botao.className = 'chip';
      botao.dataset.persona = id;
      const ponto = document.createElement('span');
      ponto.className = 'chip-ponto';
      ponto.style.background = CORES[id] || '#9fb3c8';
      const nome = document.createElement('span');
      nome.textContent = ROTULOS_PERSONA[id] || persona.nome || id;
      botao.appendChild(ponto);
      botao.appendChild(nome);
      botao.addEventListener('click', () => trocarPersona(id));
      barra.appendChild(botao);
    });
  }

  function aplicarPersona(id, dadosServidor) {
    if (!id) return;
    if (dadosServidor && !estado.personas[id]) estado.personas[id] = dadosServidor;
    estado.personaId = id;
    const persona = estado.personas[id] || { nome: id, titulo: '', icone: '⚡' };
    const cor = CORES[id] || '#00f0ff';
    raiz.style.setProperty('--cor', cor);
    raiz.style.setProperty('--cor-rgb', rgbDe(cor));
    escrever('sigla', persona.sigla || persona.nome || id);
    escrever('tituloPersona', persona.titulo || '');
    escrever('reatorIcone', persona.icone || '⚡');
    document.querySelectorAll('.chip').forEach((chip) => {
      chip.classList.toggle('ativa', chip.dataset.persona === id);
    });
  }

  async function trocarPersona(id) {
    if (id === estado.personaId) return;
    aplicarPersona(id);
    try {
      const resposta = await enviarJson('/api/persona', { persona: id });
      if (resposta.ok === false) avisar('Não consegui trocar a personalidade.', 'erro');
    } catch (erro) {
      if (!erroDeAcesso(erro)) avisar('Sem resposta do servidor.', 'erro');
    }
  }

  // ------------------------------------------------------------------ som
  const player = new Audio();
  player.preload = 'auto';
  player.setAttribute('playsinline', '');
  let contextoAudio = null;
  let liberando = null;
  const fila = [];
  const vistos = new Set();
  let tocando = false;

  function liberarAudio() {
    if (estado.audioLiberado) return Promise.resolve();
    if (liberando) return liberando;
    // O play() precisa sair no mesmo toque, antes de qualquer await (regra do Safari).
    let promessa;
    try {
      player.src = SILENCIO;
      promessa = player.play();
    } catch (erro) {
      promessa = Promise.reject(erro);
    }
    try {
      const Contexto = window.AudioContext || window.webkitAudioContext;
      if (Contexto) {
        if (!contextoAudio) contextoAudio = new Contexto();
        if (contextoAudio.state === 'suspended') contextoAudio.resume().catch(() => {});
      }
    } catch (erro) {
      contextoAudio = null;
    }
    liberando = Promise.resolve(promessa)
      .then(() => {
        estado.audioLiberado = true;
      })
      .catch(() => {
        estado.audioLiberado = false;
      })
      .then(() => {
        liberando = null;
        tocarProximo();
      });
    return liberando;
  }

  function enfileirar(id) {
    if (vistos.has(id)) return;
    vistos.add(id);
    fila.push(id);
    tocarProximo();
  }

  function tocarProximo() {
    if (!estado.audioLiberado || tocando || !fila.length) return;
    const id = fila.shift();
    tocando = true;
    player.dataset.id = String(id);
    player.src = '/api/audio/' + id + '.mp3';
    const promessa = player.play();
    if (promessa && promessa.catch) {
      promessa.catch(() => {
        tocando = false;
        fila.unshift(id);
        estado.audioLiberado = false;
        avisar('Toque na tela para liberar o som.', 'atencao', 4000);
      });
    }
  }

  function concluirAudio() {
    if (!tocando) return;
    const id = Number(player.dataset.id);
    tocando = false;
    enviarJson('/api/audio/played', { id: id }).catch(() => {});
    tocarProximo();
  }
  player.addEventListener('ended', concluirAudio);
  player.addEventListener('error', concluirAudio);

  function pararAudio() {
    fila.length = 0;
    if (tocando) {
      try {
        player.pause();
      } catch (erro) {
        /* nada */
      }
      concluirAudio();
    }
  }

  // ------------------------------------------------------------------ estado do assistente (SSE)
  function aplicarEstado(dados) {
    if (!dados || !dados.hud) return;
    if (dados.persona && dados.persona.id && dados.persona.id !== estado.personaId) {
      aplicarPersona(dados.persona.id, dados.persona);
    }
    if (!gravacao) escrever('resposta', dados.hud.last_response || '');
    estado.falando = !!dados.hud.speaking;
    const reator = $('reator');
    reator.classList.toggle('falando', estado.falando);
    if (estado.falando) reator.classList.remove('pensando');
    (dados.hud.pending_audio || []).forEach(enfileirar);
  }

  let fonteEventos = null;
  let timerConsulta = null;
  function conectarEventos() {
    if (PREVIA || !window.EventSource) {
      timerConsulta = setInterval(consultarEstado, 4000);
      consultarEstado();
      return;
    }
    fonteEventos = new EventSource('/api/events');
    fonteEventos.addEventListener('state', (evento) => {
      try {
        aplicarEstado(JSON.parse(evento.data));
      } catch (erro) {
        /* evento inválido: ignora */
      }
    });
    fonteEventos.addEventListener('parar', pararAudio);
    fonteEventos.onopen = () => {
      marcarConexao(true);
      if (timerConsulta) {
        clearInterval(timerConsulta);
        timerConsulta = null;
      }
    };
    fonteEventos.onerror = () => {
      marcarConexao(false);
      if (!timerConsulta) timerConsulta = setInterval(consultarEstado, 4000);
    };
  }

  async function consultarEstado() {
    try {
      aplicarEstado(await lerJson('/api/status'));
      if (PREVIA || !fonteEventos || fonteEventos.readyState !== 1) marcarConexao(true);
    } catch (erro) {
      marcarConexao(false);
    }
  }

  // ------------------------------------------------------------------ voz
  const VOZ = { esperaInicio: 10000, silencioFim: 2200, maximo: 30000, limiar: 0.012 };
  let gravacao = null;

  function marcarReator(classe) {
    const reator = $('reator');
    ['ouvindo', 'pensando'].forEach((nome) => reator.classList.toggle(nome, nome === classe));
  }

  async function iniciarGravacao() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      avisar('Este navegador não libera o microfone.', 'erro');
      return;
    }
    let fluxo;
    try {
      fluxo = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    } catch (erro) {
      avisar('Microfone bloqueado. Permita em Ajustes › Safari › Microfone.', 'erro', 6000);
      return;
    }
    const Contexto = window.AudioContext || window.webkitAudioContext;
    const contexto = new Contexto();
    if (contexto.state === 'suspended') {
      try {
        await contexto.resume();
      } catch (erro) {
        /* segue assim mesmo */
      }
    }
    const fonte = contexto.createMediaStreamSource(fluxo);
    const processador = contexto.createScriptProcessor(4096, 1, 1);
    const g = {
      fluxo: fluxo, contexto: contexto, fonte: fonte, processador: processador, taxa: contexto.sampleRate,
      pedacos: [], falou: false, inicio: Date.now(), ultimaVoz: Date.now(), timerChecagem: null, timerMaximo: null,
    };
    processador.onaudioprocess = (evento) => {
      const dados = new Float32Array(evento.inputBuffer.getChannelData(0));
      g.pedacos.push(dados);
      let soma = 0;
      for (let i = 0; i < dados.length; i++) soma += dados[i] * dados[i];
      if (Math.sqrt(soma / dados.length) > VOZ.limiar) {
        g.falou = true;
        g.ultimaVoz = Date.now();
      }
    };
    fonte.connect(processador);
    processador.connect(contexto.destination);
    gravacao = g;
    marcarReator('ouvindo');
    escrever('estadoVoz', 'Ouvindo… toque de novo para enviar');
    g.timerChecagem = setInterval(() => {
      const agora = Date.now();
      if (!g.falou && agora - g.inicio > VOZ.esperaInicio) pararGravacao(true);
      else if (g.falou && agora - g.ultimaVoz > VOZ.silencioFim) pararGravacao(true);
    }, 200);
    g.timerMaximo = setTimeout(() => pararGravacao(true), VOZ.maximo);
  }

  function pararGravacao(enviar) {
    if (!gravacao) return;
    const g = gravacao;
    gravacao = null;
    clearInterval(g.timerChecagem);
    clearTimeout(g.timerMaximo);
    try {
      g.processador.disconnect();
      g.fonte.disconnect();
    } catch (erro) {
      /* já desconectado */
    }
    try {
      g.fluxo.getTracks().forEach((faixa) => faixa.stop());
    } catch (erro) {
      /* nada */
    }
    try {
      g.contexto.close();
    } catch (erro) {
      /* nada */
    }
    if (!enviar || !g.falou) {
      marcarReator('');
      escrever('estadoVoz', g.falou ? 'Cancelado' : 'Não ouvi nada. Toque e fale.');
      return;
    }
    enviarVoz(g);
  }

  function codificarWav(pedacos, taxaOrigem) {
    let total = 0;
    pedacos.forEach((p) => {
      total += p.length;
    });
    const dados = new Float32Array(total);
    let posicao = 0;
    pedacos.forEach((p) => {
      dados.set(p, posicao);
      posicao += p.length;
    });
    const taxaAlvo = 16000;
    const razao = taxaOrigem / taxaAlvo;
    const n = Math.floor(dados.length / razao);
    const buffer = new ArrayBuffer(44 + n * 2);
    const visao = new DataView(buffer);
    const texto = (offset, s) => {
      for (let i = 0; i < s.length; i++) visao.setUint8(offset + i, s.charCodeAt(i));
    };
    texto(0, 'RIFF');
    visao.setUint32(4, 36 + n * 2, true);
    texto(8, 'WAVE');
    texto(12, 'fmt ');
    visao.setUint32(16, 16, true);
    visao.setUint16(20, 1, true);
    visao.setUint16(22, 1, true);
    visao.setUint32(24, taxaAlvo, true);
    visao.setUint32(28, taxaAlvo * 2, true);
    visao.setUint16(32, 2, true);
    visao.setUint16(34, 16, true);
    texto(36, 'data');
    visao.setUint32(40, n * 2, true);
    for (let i = 0; i < n; i++) {
      const inicio = Math.floor(i * razao);
      const fim = Math.min(Math.floor((i + 1) * razao), dados.length);
      let soma = 0;
      let contagem = 0;
      for (let j = inicio; j < fim; j++) {
        soma += dados[j];
        contagem++;
      }
      const amostra = Math.max(-1, Math.min(1, contagem ? soma / contagem : 0));
      visao.setInt16(44 + i * 2, amostra < 0 ? amostra * 0x8000 : amostra * 0x7fff, true);
    }
    return new Blob([buffer], { type: 'audio/wav' });
  }

  async function enviarVoz(g) {
    marcarReator('pensando');
    escrever('estadoVoz', 'Interpretando…');
    try {
      const wav = codificarWav(g.pedacos, g.taxa);
      const resposta = await chamar('/api/voice', { method: 'POST', headers: { 'Content-Type': 'audio/wav' }, body: wav });
      const dados = await resposta.json();
      if (dados.ok) {
        escrever('estadoVoz', 'Você: “' + (dados.text || '') + '”');
      } else {
        escrever('estadoVoz', dados.error || 'Não entendi. Toque e fale de novo.');
        marcarReator('');
      }
    } catch (erro) {
      escrever('estadoVoz', 'Falha ao enviar a voz.');
      marcarReator('');
    }
    setTimeout(() => {
      if (!gravacao) $('reator').classList.remove('pensando');
    }, 20000);
  }

  $('reator').addEventListener('click', () => {
    liberarAudio();
    if (gravacao) {
      pararGravacao(true);
      return;
    }
    if (tocando || estado.falando) {
      pararAudio();
      enviarJson('/api/stop').catch(() => {});
    }
    iniciarGravacao();
  });

  // ------------------------------------------------------------------ câmera do dock e tela acesa
  let fluxoCamera = null;
  let timerCamera = null;
  let enviandoQuadro = false;

  async function ligarCameraDock() {
    if (PREVIA) return;
    if (fluxoCamera && fluxoCamera.active) return;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return;
    try {
      fluxoCamera = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: 'environment' }, width: { ideal: 1280 }, height: { ideal: 720 } },
        audio: false,
      });
      const video = $('cameraDock');
      video.srcObject = fluxoCamera;
      try {
        await video.play();
      } catch (erro) {
        /* o próximo toque tenta de novo */
      }
      if (!timerCamera) timerCamera = setInterval(enviarQuadro, 500);
    } catch (erro) {
      fluxoCamera = null;
    }
  }

  function enviarQuadro() {
    if (document.hidden || enviandoQuadro || !fluxoCamera || !fluxoCamera.active) return;
    const video = $('cameraDock');
    if (video.readyState < 2 || !video.videoWidth) return;
    enviandoQuadro = true;
    const canvas = $('canvasDock');
    let largura = video.videoWidth;
    let altura = video.videoHeight;
    if (largura > 800) {
      altura = Math.round((altura * 800) / largura);
      largura = 800;
    }
    canvas.width = largura;
    canvas.height = altura;
    canvas.getContext('2d').drawImage(video, 0, 0, largura, altura);
    canvas.toBlob((blob) => {
      if (!blob) {
        enviandoQuadro = false;
        return;
      }
      fetch('/api/camera/frame', { method: 'POST', headers: { 'Content-Type': 'image/jpeg' }, body: blob, credentials: 'same-origin' })
        .catch(() => {})
        .then(() => {
          enviandoQuadro = false;
        });
    }, 'image/jpeg', 0.68);
  }

  let travaTela = null;
  async function manterTelaAcesa() {
    if (!('wakeLock' in navigator) || travaTela) return;
    try {
      travaTela = await navigator.wakeLock.request('screen');
      travaTela.addEventListener('release', () => {
        travaTela = null;
      });
    } catch (erro) {
      travaTela = null;
    }
  }

  // ------------------------------------------------------------------ casa (Home Assistant)
  async function carregarCasa() {
    try {
      renderCasa(await lerJson('/api/casa'));
    } catch (erro) {
      if (!erroDeAcesso(erro)) escrever('avisoCasa', 'Home Assistant sem resposta');
    }
  }

  function renderCasa(dados) {
    escrever('avisoCasa', dados.ok ? '' : dados.erro || 'Home Assistant sem resposta');
    const grade = $('gradeCasa');
    (dados.dispositivos || []).forEach((disp) => {
      estado.casa[disp.chave] = disp;
      let cartao = grade.querySelector('.cartao[data-chave="' + disp.chave + '"]');
      if (!cartao) {
        cartao = criarCartaoCasa(disp);
        grade.appendChild(cartao);
      }
      atualizarCartao(cartao, disp);
    });
  }

  function criarCartaoCasa(disp) {
    const cartao = document.createElement('button');
    cartao.className = 'cartao';
    cartao.dataset.chave = disp.chave;
    cartao.innerHTML =
      '<span class="cartao-icone"></span>' +
      '<span class="cartao-texto"><span class="cartao-nome"></span><span class="cartao-estado"></span></span>' +
      '<span class="cartao-led"></span>';
    const chave = disp.chave;
    const aoSegurar = disp.tipo === 'dimmer' ? () => abrirBrilho(chave) : null;
    tocarOuSegurar(cartao, () => comandarCasa(chave, 'alternar'), aoSegurar);
    return cartao;
  }

  function atualizarCartao(cartao, disp) {
    cartao.querySelector('.cartao-icone').textContent = disp.icone || '•';
    cartao.querySelector('.cartao-nome').textContent = disp.nome;
    let rotulo = disp.rotulo || '';
    if (disp.tipo === 'dimmer' && disp.ligado && !vazio(disp.brilho)) rotulo += ' · ' + disp.brilho + '%';
    if (disp.tipo === 'aspirador' && !vazio(disp.bateria)) rotulo += ' · ' + disp.bateria + '%';
    cartao.querySelector('.cartao-estado').textContent = rotulo;
    cartao.classList.toggle('ligado', disp.ligado === true);
    cartao.classList.toggle('indisponivel', disp.disponivel === false);
  }

  async function comandarCasa(chave, acao, valor) {
    const disp = estado.casa[chave];
    if (!disp) return;
    if (disp.disponivel === false && acao !== 'ligar' && !(disp.tipo === 'tv' && acao === 'alternar')) {
      avisar(disp.nome + ' está indisponível no momento.', 'atencao');
      return;
    }
    const cartao = document.querySelector('.cartao[data-chave="' + chave + '"]');
    if (cartao) cartao.classList.add('pendente');
    try {
      const resposta = await enviarJson('/api/casa', { chave: chave, acao: acao, valor: valor || '' });
      if (resposta.estado) renderCasa(resposta.estado);
      if (resposta.ok === false) avisar(resposta.mensagem || resposta.error || 'O comando falhou.', 'erro', 4500);
    } catch (erro) {
      if (!erroDeAcesso(erro)) avisar('Sem resposta do servidor.', 'erro');
    } finally {
      if (cartao) cartao.classList.remove('pendente');
    }
  }

  let chaveBrilho = '';
  function abrirBrilho(chave) {
    const disp = estado.casa[chave];
    if (!disp) return;
    if (disp.disponivel === false) {
      avisar(disp.nome + ' está indisponível no momento.', 'atencao');
      return;
    }
    chaveBrilho = chave;
    const valor = disp.ligado && !vazio(disp.brilho) ? disp.brilho : 60;
    escrever('brilhoTitulo', disp.nome);
    $('brilhoControle').value = valor;
    escrever('brilhoValor', valor + '%');
    $('folhaBrilho').hidden = false;
  }

  function fecharBrilho() {
    $('folhaBrilho').hidden = true;
  }

  function aplicarBrilho(valor) {
    fecharBrilho();
    comandarCasa(chaveBrilho, 'brilho', String(valor));
  }

  $('brilhoControle').addEventListener('input', () => escrever('brilhoValor', $('brilhoControle').value + '%'));
  document.querySelectorAll('[data-brilho]').forEach((botao) => {
    botao.addEventListener('click', () => aplicarBrilho(Number(botao.dataset.brilho)));
  });
  $('brilhoAplicar').addEventListener('click', () => aplicarBrilho(Number($('brilhoControle').value)));
  $('brilhoDesligar').addEventListener('click', () => {
    fecharBrilho();
    comandarCasa(chaveBrilho, 'desligar');
  });
  $('brilhoFechar').addEventListener('click', fecharBrilho);
  $('folhaBrilho').addEventListener('click', (evento) => {
    if (evento.target === $('folhaBrilho')) fecharBrilho();
  });

  // ------------------------------------------------------------------ braço
  function renderBraco() {
    const grade = $('gradeBraco');
    grade.innerHTML = '';
    estado.gestos.forEach((gesto) => {
      const cartao = document.createElement('button');
      cartao.className = 'cartao gesto';
      cartao.innerHTML = '<span class="cartao-icone"></span><span class="cartao-nome"></span>';
      cartao.querySelector('.cartao-icone').textContent = gesto.icone || '🦾';
      cartao.querySelector('.cartao-nome').textContent = gesto.nome;
      cartao.addEventListener('click', () => moverBraco(gesto, cartao));
      grade.appendChild(cartao);
    });
  }

  async function moverBraco(gesto, cartao) {
    cartao.classList.add('pendente');
    try {
      const resposta = await enviarJson('/api/arm', { acao: gesto.acao });
      avisar(resposta.response || gesto.nome + ' enviado ao braço.', resposta.ok === false ? 'erro' : '');
    } catch (erro) {
      if (!erroDeAcesso(erro)) avisar('Sem resposta do servidor.', 'erro');
    } finally {
      cartao.classList.remove('pendente');
    }
  }

  // ------------------------------------------------------------------ abas
  document.querySelectorAll('.aba').forEach((aba) => {
    aba.addEventListener('click', () => {
      estado.aba = aba.dataset.aba;
      document.querySelectorAll('.aba').forEach((outra) => outra.classList.toggle('ativa', outra === aba));
      $('gradeCasa').hidden = estado.aba !== 'casa';
      $('gradeBraco').hidden = estado.aba !== 'braco';
      if (estado.aba === 'casa') carregarCasa();
    });
  });

  // ------------------------------------------------------------------ impressora
  function alertaAtivo(painel) {
    return !!(painel && painel.obico && painel.obico.alerta);
  }

  async function carregarImpressora() {
    try {
      const painel = await lerJson('/api/printer');
      estado.impressora = painel;
      renderBotaoImpressora(painel);
      if (estado.telaImpressora) renderTelaImpressora(painel);
      verificarAlerta(painel);
    } catch (erro) {
      if (!erroDeAcesso(erro)) escrever('biEstado', 'sem resposta do servidor');
    }
  }

  function renderBotaoImpressora(painel) {
    const botao = $('botaoImpressora');
    let texto = painel.rotulo || (painel.online ? 'PRONTA' : 'OFFLINE');
    if (painel.imprimindo && painel.termino) texto += ' · termina ' + painel.termino;
    if (alertaAtivo(painel)) texto = 'ALERTA DO OBICO · ' + texto;
    escrever('biEstado', texto);
    const pct = painel.imprimindo && !vazio(painel.progresso) ? Math.min(100, painel.progresso) : 0;
    $('biBarra').style.width = pct + '%';
    botao.classList.toggle('imprimindo', !!painel.imprimindo);
    botao.classList.toggle('offline', !painel.online);
    botao.classList.toggle('alerta', alertaAtivo(painel));
  }

  function verificarAlerta(painel) {
    if (!alertaAtivo(painel)) return;
    const chave = painel.arquivo || 'sem-arquivo';
    if (estado.telaImpressora || estado.alertaDispensado === chave) return;
    abrirTelaImpressora();
    avisar('O Obico detectou possível falha na impressão.', 'erro', 6000);
  }

  function chip(id, texto, classe) {
    const elemento = $(id);
    elemento.textContent = texto;
    elemento.className = 'ti-chip' + (classe ? ' ' + classe : '');
    elemento.hidden = false;
  }

  function renderTelaImpressora(painel) {
    const rotuloEstado = $('tiEstado');
    rotuloEstado.textContent = '🖨️ ' + (painel.estado || '--');
    rotuloEstado.className = 'ti-estado' + (painel.imprimindo ? ' ok' : painel.online ? '' : ' erro');
    escrever('tiHora', painel.hora || '');
    escrever('tiArquivo', painel.arquivo || (painel.online ? 'Nenhum arquivo em impressão' : 'Impressora sem resposta'));
    $('tiAlerta').hidden = !alertaAtivo(painel);

    const pct = painel.imprimindo && !vazio(painel.progresso) ? painel.progresso : null;
    $('tiBarra').style.width = (pct === null ? 0 : Math.min(100, pct)) + '%';
    escrever('tiPct', pct === null ? '--%' : numero(pct, 1) + '%');
    escrever('tiCamada', painel.camada ? painel.camada[0] + ' / ' + painel.camada[1] : '--');
    escrever('tiRestam', painel.restante_s ? duracao(painel.restante_s) : '--');
    escrever('tiTermino', painel.termino || '--');
    escrever('tiBico', temperatura(painel.bico));
    escrever('tiMesa', temperatura(painel.mesa));
    escrever(
      'tiFilamento',
      painel.filamento_m
        ? numero(painel.filamento_m[0], 1) + (vazio(painel.filamento_m[1]) ? '' : ' / ' + numero(painel.filamento_m[1], 1)) + ' m'
        : '--'
    );

    const obico = painel.obico;
    if (!obico || obico.configurado === false) chip('chipObico', 'OBICO: NÃO CONFIGURADO', '');
    else if (obico.erro) chip('chipObico', 'OBICO: SEM RESPOSTA', 'erro');
    else if (!obico.conectado) chip('chipObico', 'OBICO: AGENTE DESCONECTADO', 'erro');
    else if (obico.alerta) chip('chipObico', 'OBICO: ALERTA DE FALHA', 'erro');
    else if (!obico.vigiando) chip('chipObico', 'OBICO: SEM VIGIAR', 'aviso');
    else {
      const classe = obico.nivel === 'tudo certo' ? 'ok' : obico.nivel === 'suspeito' ? 'aviso' : 'erro';
      chip('chipObico', 'OBICO: ' + String(obico.nivel).toUpperCase() + ' ' + obico.risco + '%', classe);
    }

    const pi = painel.raspberry;
    if (!pi || pi.erro) chip('chipPi', 'RASPBERRY: SEM RESPOSTA', 'erro');
    else if (pi.subtensao) chip('chipPi', 'RASPBERRY: SUBTENSÃO', 'erro');
    else if (pi.servicos_parados && pi.servicos_parados.length) chip('chipPi', 'PARADO: ' + pi.servicos_parados.join(', ').toUpperCase(), 'aviso');
    else if (pi.limite_termico) chip('chipPi', 'RASPBERRY ' + numero(pi.cpu_temp) + '° · LIMITE TÉRMICO', 'aviso');
    else if (pi.subtensao_ocorreu) chip('chipPi', 'RASPBERRY: HOUVE SUBTENSÃO', 'aviso');
    else chip('chipPi', 'RASPBERRY ' + numero(pi.cpu_temp) + '° · CPU ' + numero(pi.cpu_pct) + '%', 'ok');

    if (painel.filamento_presente === false) chip('chipVentilador', 'SEM FILAMENTO NO SENSOR', 'erro');
    else chip('chipVentilador', 'VENTILADOR ' + (vazio(painel.ventilador_pct) ? '--' : painel.ventilador_pct + '%'), '');

    const sensores = painel.sensores_c || {};
    const placa = Object.keys(sensores).find((nome) => nome.indexOf('raspberry') === -1);
    if (placa) chip('chipPlaca', placa.toUpperCase() + ' ' + Math.round(sensores[placa]) + '°', sensores[placa] >= 80 ? 'aviso' : '');
    else $('chipPlaca').hidden = true;

    const camera = painel.camera || {};
    if (!camera.ok) escrever('tiAvisoCamera', 'Câmera Pi sem resposta');
    else escrever('tiAvisoCamera', camera.escura ? 'Imagem escura: luz da impressora apagada' : '');

    const botao = $('botaoPausa');
    if (painel.estado === 'IMPRIMINDO') {
      botao.dataset.acao = 'pausar';
      botao.dataset.rotulo = 'Segure 3 s para PAUSAR';
      botao.disabled = false;
    } else if (painel.estado === 'PAUSADA') {
      botao.dataset.acao = 'retomar';
      botao.dataset.rotulo = 'Segure 3 s para RETOMAR';
      botao.disabled = false;
    } else {
      botao.dataset.acao = '';
      botao.dataset.rotulo = 'Sem impressão ativa';
      botao.disabled = true;
    }
    if (!botao.classList.contains('segurando')) escrever('pausaTexto', botao.dataset.rotulo);
  }

  function configurarBotaoPausa() {
    const botao = $('botaoPausa');
    let timer = null;
    const cancelar = () => {
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
      if (botao.classList.contains('segurando')) {
        botao.classList.remove('segurando');
        escrever('pausaTexto', botao.dataset.rotulo || '');
      }
    };
    botao.addEventListener('pointerdown', (evento) => {
      if (botao.disabled || !botao.dataset.acao) return;
      evento.preventDefault();
      const acao = botao.dataset.acao;
      botao.classList.add('segurando');
      escrever('pausaTexto', 'Continue segurando…');
      timer = setTimeout(async () => {
        timer = null;
        botao.classList.remove('segurando');
        escrever('pausaTexto', acao === 'pausar' ? 'Pausando…' : 'Retomando…');
        try {
          const resposta = await enviarJson('/api/printer/pausa', { acao: acao });
          avisar(resposta.mensagem || resposta.error || 'Comando enviado.', resposta.ok ? '' : 'erro', 4500);
        } catch (erro) {
          if (!erroDeAcesso(erro)) avisar('Sem resposta do servidor.', 'erro');
        }
        carregarImpressora();
      }, 3000);
    });
    ['pointerup', 'pointerleave', 'pointercancel'].forEach((tipo) => botao.addEventListener(tipo, cancelar));
    botao.addEventListener('contextmenu', (evento) => evento.preventDefault());
  }

  let timerVideo = null;
  function ligarVideo() {
    $('tiVideo').src = '/camera/pi.mjpg?t=' + Date.now();
  }

  $('tiVideo').addEventListener('error', () => {
    if (!estado.telaImpressora) return;
    escrever('tiAvisoCamera', 'Câmera Pi sem resposta. Tentando de novo…');
    setTimeout(() => {
      if (estado.telaImpressora) ligarVideo();
    }, 5000);
  });

  function abrirTelaImpressora() {
    if (estado.telaImpressora) return;
    estado.telaImpressora = true;
    $('telaImpressora').hidden = false;
    if (estado.impressora) renderTelaImpressora(estado.impressora);
    if (!PREVIA) ligarVideo();
    clearInterval(timerVideo);
    timerVideo = setInterval(ligarVideo, 20 * 60 * 1000);
    carregarImpressora();
  }

  function fecharTelaImpressora() {
    estado.telaImpressora = false;
    $('telaImpressora').hidden = true;
    clearInterval(timerVideo);
    timerVideo = null;
    $('tiVideo').src = GIF_VAZIO;
    if (alertaAtivo(estado.impressora)) estado.alertaDispensado = estado.impressora.arquivo || 'sem-arquivo';
  }

  $('botaoImpressora').addEventListener('click', abrirTelaImpressora);
  $('tiFechar').addEventListener('click', fecharTelaImpressora);
  configurarBotaoPausa();

  // ------------------------------------------------------------------ ciclo
  function tique() {
    if (document.hidden) return;
    estado.tique += 1;
    if (estado.telaImpressora || estado.tique % 3 === 0) carregarImpressora();
    if (!estado.telaImpressora && estado.aba === 'casa' && estado.tique % 2 === 0) carregarCasa();
  }

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      if (estado.telaImpressora) $('tiVideo').src = GIF_VAZIO;
      return;
    }
    manterTelaAcesa();
    ligarCameraDock();
    carregarCasa();
    carregarImpressora();
    if (estado.telaImpressora && !PREVIA) ligarVideo();
  });

  const telaInicio = $('desbloqueio');
  if (PREVIA) telaInicio.hidden = true;
  telaInicio.addEventListener('click', () => {
    telaInicio.hidden = true;
    liberarAudio().then(() => {
      if (!estado.audioLiberado) avisar('Toque de novo na tela para liberar o som.', 'atencao', 4000);
    });
    manterTelaAcesa();
    ligarCameraDock();
  });
  document.addEventListener(
    'click',
    () => {
      if (!estado.audioLiberado) liberarAudio();
      manterTelaAcesa();
    },
    true
  );

  async function iniciar() {
    atualizarRelogio();
    setInterval(atualizarRelogio, 5000);
    try {
      const config = await lerJson('/api/hud/config');
      (config.personas || []).forEach((persona) => {
        estado.personas[persona.id] = persona;
        estado.ordemPersonas.push(persona.id);
      });
      estado.gestos = config.gestos || [];
      renderPersonas();
      renderBraco();
      aplicarPersona(config.atual || estado.ordemPersonas[0]);
    } catch (erro) {
      if (!erroDeAcesso(erro)) avisar('Não consegui carregar a configuração do HUD.', 'erro', 6000);
    }
    conectarEventos();
    carregarCasa();
    carregarImpressora();
    setInterval(tique, 3000);
    ligarCameraDock();
    if (parametros.get('painel') === 'impressora') abrirTelaImpressora();
  }

  iniciar();
})();
