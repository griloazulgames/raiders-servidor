"""Servidor das salas do Raiders.

Junta ate 4 jogadores por um codigo e repassa as mensagens de um para o outro. Quem manda nas regras
e o jogo de quem criou a sala; aqui nada e interpretado, gravado em disco nem registrado.
So usa o que ja vem com o Python 3.11 ou mais novo.

    python servidor.py            porta 8766 (ou a da variavel PORT, que o Render define)

Mensagens binarias: uma fila de pedacos [tamanho u16][pessoa i32][modo u8][dados].
Na ida, "pessoa" e para quem vai (0 = todos, -5 = todos menos a 5). Na volta, e de quem veio.
Quem chega so conhece o anfitriao; depois que ele manda os personagens e avisa "pronto", o servidor
apresenta a pessoa aos outros. Sem isso, noticias de um jogador chegariam antes de ele existir na tela.
modo 2 = precisa chegar; os outros podem ser descartados se a internet de alguem travar.
"""
import asyncio, base64, collections, hashlib, json, os, secrets, signal, struct, time

VERSAO = 1                  # muda quando jogos antigos nao conseguem mais conversar com o servidor
PORTA = int(os.environ.get("PORT", "8766"))
ENDERECO = os.environ.get("HOST", "0.0.0.0")
LETRAS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"      # sem I, L, O, 0 e 1, que se confundem
MAX_GENTE = 4
MAX_SALAS = int(os.environ.get("MAX_SALAS", "40"))
MAX_CONEXOES = MAX_SALAS * MAX_GENTE + 20
MAX_MENSAGEM = 70_000
MAX_POR_SEGUNDO = 200_000   # bytes que uma pessoa pode mandar
CALADO = float(os.environ.get("CALADO", "20"))      # segundos sem mensagem ate considerar que caiu
TRAVADO = 24_000            # bytes parados na saida: descarta o que nao precisa chegar
ATRASO = float(os.environ.get("ATRASO", "0"))       # so para testes: imita a distancia do servidor
PEDACO = struct.Struct("<HiB")

salas = {}
conexoes = 0
saiu_bytes = 0


class Fim(Exception):
    pass


class Sala:
    def __init__(self, codigo, jogo):
        self.codigo = codigo
        self.jogo = jogo            # versao do jogo de quem criou
        self.gente = {}
        self.proximo = 2            # quem criou e sempre o 1

    def avisar(self, msg, menos=None):
        for p in list(self.gente.values()):
            if p is not menos:
                p.dizer(msg)


class Pessoa:
    def __init__(self, escritor):
        self.w = escritor
        self.sala = None
        self.id = 0
        self.pronto = False         # ja foi apresentada aos outros convidados
        self.fila = collections.deque()

    def travada(self):
        return self.w.transport.get_write_buffer_size() > TRAVADO

    def mandar(self, q):
        if ATRASO:
            self.fila.append(q)
            asyncio.get_running_loop().call_later(ATRASO, lambda: self.escrever(self.fila.popleft()))
        else:
            self.escrever(q)

    def escrever(self, q):
        global saiu_bytes
        if self.w.is_closing():
            return
        if self.w.transport.get_write_buffer_size() > 400_000:      # internet travada: solta a pessoa
            self.w.transport.abort()
            return
        saiu_bytes += len(q)
        self.w.write(q)

    def dizer(self, msg):
        self.mandar(quadro(1, json.dumps(msg, ensure_ascii=False).encode()))


def quadro(tipo, dados):
    n = len(dados)
    if n < 126:
        return bytes((0x80 | tipo, n)) + dados
    if n < 65536:
        return struct.pack("!BBH", 0x80 | tipo, 126, n) + dados
    return struct.pack("!BBQ", 0x80 | tipo, 127, n) + dados


async def ler_mensagem(r, pessoa):
    """Devolve (tipo, dados) de uma mensagem inteira: 1 texto, 2 binario."""
    tipo, junto = 0, b""
    while True:
        a, b = await r.readexactly(2)
        op, n = a & 15, b & 127
        if a & 0x70 or not b & 0x80:
            raise Fim
        if n == 126:
            n = struct.unpack("!H", await r.readexactly(2))[0]
        elif n == 127:
            n = struct.unpack("!Q", await r.readexactly(8))[0]
        if n + len(junto) > MAX_MENSAGEM:
            raise Fim
        m = await r.readexactly(4)
        d = await r.readexactly(n)
        if n:
            masc = (m * (n // 4 + 1))[:n]
            d = (int.from_bytes(d, "big") ^ int.from_bytes(masc, "big")).to_bytes(n, "big")
        if op == 8:
            pessoa.mandar(quadro(8, d[:2]))
            raise Fim
        if op == 9:
            pessoa.mandar(quadro(10, d[:125]))
            continue
        if op == 10:
            continue
        if op in (1, 2):
            tipo = op
        elif op != 0 or not tipo:
            raise Fim
        junto += d
        if a & 0x80:
            return tipo, junto


def limpo(t, n):
    return "".join(c for c in str(t) if c.isprintable()).strip()[:n]


def criar(p, m):
    if len(salas) >= MAX_SALAS:
        return "O servidor está cheio. Tente daqui a pouco."
    codigo = ""
    while not codigo or codigo in salas:
        codigo = "".join(secrets.choice(LETRAS) for _ in range(5))
    p.sala = salas[codigo] = Sala(codigo, limpo(m.get("jogo", ""), 20))
    p.id = 1
    p.pronto = True
    p.sala.gente[1] = p
    p.dizer({"t": "ola", "id": 1, "sala": codigo, "gente": []})
    return ""


def entrar(p, m):
    codigo = limpo(m.get("sala", ""), 8).upper()
    s = salas.get(codigo)
    if s is None:
        return "Não achei a sala %s. Confira o código." % codigo
    jogo = limpo(m.get("jogo", ""), 20)
    if jogo != s.jogo:
        return "A sala usa a versão %s do jogo e a sua é a %s. Todos precisam da mesma." % (s.jogo, jogo)
    if len(s.gente) >= MAX_GENTE:
        return "A sala %s já está cheia." % codigo
    p.sala, p.id = s, s.proximo
    s.proximo += 1
    s.gente[1].dizer({"t": "entrou", "id": p.id})
    p.dizer({"t": "ola", "id": p.id, "sala": codigo, "gente": sorted(s.gente)})
    s.gente[p.id] = p
    return ""


def sair(p):
    s, p.sala = p.sala, None
    if s is None or s.gente.pop(p.id, None) is None:
        return
    if p.id == 1:                   # quem criou saiu: a partida acaba para todos
        salas.pop(s.codigo, None)
        s.avisar({"t": "fechou"})
        for o in s.gente.values():
            o.sala = None
        s.gente = {}
    else:
        s.avisar({"t": "saiu", "id": p.id})


def apresentar(p, m):
    """O anfitriao ja mandou os personagens para quem chegou."""
    novo = p.sala.gente.get(m.get("id")) if p.sala and p.id == 1 else None
    if novo and not novo.pronto:
        novo.pronto = True
        for o in list(p.sala.gente.values()):
            if o.id != 1 and o is not novo:
                o.dizer({"t": "entrou", "id": novo.id})


def repassar(p, d):
    """Abre a mensagem e monta uma so para cada destino."""
    gente = p.sala.gente
    prontos = {}
    i, n = 0, len(d)
    while i < n:
        tam, para, modo = PEDACO.unpack_from(d, i)
        i += PEDACO.size
        if i + tam > n:
            raise Fim
        pedaco = PEDACO.pack(tam, p.id, modo) + d[i:i + tam]
        i += tam
        if para > 0:
            destinos = (para,) if para in gente and para != p.id else ()
        else:
            destinos = [k for k in gente if k != p.id and k != -para and (p.id == 1 or gente[k].pronto)]
        for k in destinos:
            if modo == 2 or not gente[k].travada():
                prontos.setdefault(k, []).append(pedaco)
    for k, partes in prontos.items():
        gente[k].mandar(quadro(2, b"".join(partes)))


PAGINA = "Servidor do Raiders no ar.\n".encode()


async def http(r, w):
    """Le o pedido. True se virou WebSocket; senao responde a pagina e devolve False."""
    bruto = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 10)
    linhas = bruto.decode("latin-1").split("\r\n")
    cab = {k.strip().lower(): v.strip() for k, _, v in (l.partition(":") for l in linhas[1:])}
    chave = cab.get("sec-websocket-key")
    if cab.get("upgrade", "").lower() == "websocket" and chave and conexoes <= MAX_CONEXOES:
        aceito = base64.b64encode(hashlib.sha1((chave + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        w.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n" % aceito).encode())
        return True
    corpo = b"" if linhas[0].startswith("HEAD") else PAGINA
    w.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(PAGINA) + corpo)
    await w.drain()
    return False


async def conexao(r, w):
    global conexoes
    conexoes += 1
    p = Pessoa(w)
    try:
        if not await http(r, w):
            return
        janela, recebido, mensagens = time.monotonic(), 0, 0
        while True:
            tipo, d = await asyncio.wait_for(ler_mensagem(r, p), CALADO)
            recebido += len(d)
            mensagens += 1
            if time.monotonic() - janela > 5.0:
                janela, recebido, mensagens = time.monotonic(), 0, 0
            if recebido > 5 * MAX_POR_SEGUNDO or mensagens > 5 * 150:
                raise Fim
            if tipo == 2:
                if p.sala:
                    repassar(p, d)
                continue
            m = json.loads(d)
            if not isinstance(m, dict):
                raise Fim
            t = m.get("t")
            if t == "ping":
                p.dizer({"t": "pong", "c": int(m.get("c", 0))})
            elif t == "pronto":
                apresentar(p, m)
            elif t in ("criar", "entrar") and not p.id:
                if m.get("v") != VERSAO:
                    erro = "Este jogo é de outra versão. Baixe a mais nova."
                else:
                    erro = criar(p, m) if t == "criar" else entrar(p, m)
                if erro:
                    p.dizer({"t": "erro", "x": erro})
                    # quem fecha e o jogo, depois de ler o motivo: se fechasse aqui, ele perderia a mensagem
                    async with asyncio.timeout(5):
                        while True:
                            await ler_mensagem(r, p)
            else:
                raise Fim
    except (Fim, OSError, EOFError, asyncio.TimeoutError, asyncio.LimitOverrunError, ValueError, KeyError, TypeError,
            OverflowError, RecursionError, struct.error):
        pass
    finally:
        conexoes -= 1
        sair(p)
        w.close()


async def contar():
    """So para testes (CONTAR=1): quanto o servidor manda e quanto processador usa."""
    antes, cpu = 0, time.process_time()
    while True:
        await asyncio.sleep(5)
        print("USO %.1f KB/s, processador %.1f%%, %d pessoas" % ((saiu_bytes - antes) / 5120, (time.process_time() - cpu) * 20, conexoes), flush=True)
        antes, cpu = saiu_bytes, time.process_time()


async def principal():
    srv = await asyncio.start_server(conexao, ENDERECO, PORTA, limit=131072)
    print("Servidor do Raiders na porta %d" % PORTA, flush=True)
    fim = asyncio.Event()
    try:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, fim.set)
    except NotImplementedError:      # Windows
        pass
    conta = asyncio.create_task(contar()) if os.environ.get("CONTAR") else None
    async with srv:
        await fim.wait()
    if conta:
        conta.cancel()


if __name__ == "__main__":
    try:
        asyncio.run(principal())
    except KeyboardInterrupt:
        pass
