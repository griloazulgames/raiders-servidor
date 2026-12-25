"""Liga o servidor numa porta de teste e confere as regras. python teste_servidor.py"""
import asyncio, base64, json, os, struct, subprocess, sys

PORTA = 18766
P = struct.Struct("<HiB")
falhas = 0


def ver(nome, ok, x=""):
    global falhas
    falhas += not ok
    print("ok    " if ok else "FALHA ", nome, "" if ok else x)


def pedaco(para, dados, modo=2):
    return P.pack(len(dados), para, modo) + dados


class C:
    async def abrir(self):
        self.r, self.w = await asyncio.open_connection("127.0.0.1", PORTA)
        k = base64.b64encode(os.urandom(16)).decode()
        self.w.write(("GET / HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % k).encode())
        assert b"101" in await self.r.readuntil(b"\r\n\r\n")
        return self

    def manda(self, d, tipo=1, fim=0x80):
        if not isinstance(d, bytes):
            d = json.dumps(d).encode()
        m, n = os.urandom(4), len(d)
        cab = bytes((fim | tipo, 0x80 | n)) if n < 126 else struct.pack("!BBH", fim | tipo, 0x80 | 126, n) if n < 65536 else struct.pack("!BBQ", fim | tipo, 0x80 | 127, n)
        self.w.write(cab + m + bytes(b ^ m[i % 4] for i, b in enumerate(d)))

    async def le(self, t=1.5):
        """Proxima mensagem: dict, lista de (de, modo, dados), ou None se fechou ou nada veio."""
        try:
            async with asyncio.timeout(t):
                a, n = await self.r.readexactly(2)
                if n == 126:
                    n = struct.unpack("!H", await self.r.readexactly(2))[0]
                d = await self.r.readexactly(n)
        except (asyncio.TimeoutError, EOFError, OSError):
            return None
        if a & 15 == 1:
            return json.loads(d)
        if a & 15 != 2:
            return None
        i, lista = 0, []
        while i < n:
            tam, de, modo = P.unpack_from(d, i)
            lista.append((de, modo, d[i + 7:i + 7 + tam]))
            i += 7 + tam
        return lista

    async def pede(self, t, sala="", jogo="1", v=1):
        await self.abrir()
        self.manda({"t": t, "v": v, "jogo": jogo, "sala": sala})
        return await self.le()


async def testes():
    r, w = await asyncio.open_connection("127.0.0.1", PORTA)
    w.write(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
    ver("pagina para o Render conferir", b"200 OK" in await r.read())
    a = C(); o = await a.pede("criar")
    cod = o["sala"]
    ver("cria sala", len(cod) == 5 and o["id"] == 1, o)
    b = C(); x = await b.pede("entrar", cod.lower())
    ver("entra em minusculas", x["id"] == 2 and x["gente"] == [1], x)
    ver("quem criou fica sabendo", await a.le() == {"t": "entrou", "id": 2})
    a.manda({"t": "pronto", "id": 2})
    c = C(); x = await c.pede("entrar", cod)
    ver("terceiro ve os dois", x["id"] == 3 and x["gente"] == [1, 2], x)
    await a.le(); ver("os outros ainda nao sabem", await b.le(0.3) is None)
    b.manda(pedaco(0, b"cedo"), 2); a.manda(pedaco(3, b"boneco"), 2); a.manda({"t": "pronto", "id": 3})
    ver("primeiro chega o do anfitriao", await c.le() == [(1, 2, b"boneco")] and await a.le() == [(2, 2, b"cedo")])
    ver("depois e apresentado", await b.le() == {"t": "entrou", "id": 3})
    b.manda({"t": "pronto", "id": 3})
    for nome, args in [("codigo errado", ("entrar", "ZZZZZ")), ("jogo de outra versao", ("entrar", cod, "2")), ("servidor de outra versao", ("criar", "", "1", 9))]:
        x = await C().pede(*args)
        ver(nome, x["t"] == "erro", x)
    z = C(); await z.abrir(); z.manda({"t": "entrar", "v": 1, "jogo": "1", "sala": "ZZZZZ"}); z.manda({"t": "ping", "c": 1})
    x = await z.le(); ver("depois do erro espera o jogo fechar", x["t"] == "erro" and await z.le(0.5) is None and not z.r.at_eof(), x)
    a.manda(pedaco(0, b"todos") + pedaco(3, b"so o 3", 0) + pedaco(-2, b"menos o 2") + pedaco(9, b"ninguem"), 2)
    ver("2 recebe o dele", await b.le() == [(1, 2, b"todos")])
    ver("3 recebe junto e em ordem", await c.le() == [(1, 2, b"todos"), (1, 0, b"so o 3"), (1, 2, b"menos o 2")])
    ver("quem mandou nao recebe", await a.le(0.4) is None)
    b.manda(pedaco(3, b"direto"), 2)
    ver("de um convidado para outro", await c.le() == [(2, 2, b"direto")])
    grande = os.urandom(60000); a.manda(pedaco(2, grande), 2)
    ver("mensagem grande", await b.le() == [(1, 2, grande)])
    a.manda({"t": "ping", "c": 7}); ver("ping", await a.le() == {"t": "pong", "c": 7})
    m = pedaco(2, b"partido"); a.manda(m[:5], 2, 0); a.manda(m[5:], 0)
    ver("mensagem em pedacos", await b.le() == [(1, 2, b"partido")])
    for nome, lixo, tipo in [("json ruim", b"{", 1), ("lista", b"[1]", 1), ("pedido estranho", b'{"t":"oi"}', 1), ("ping absurdo", b'{"t":"ping","c":1e999}', 1), ("tamanho mentiroso", P.pack(900, 1, 2) + b"x", 2), ("cortado", b"\x01\x00", 2)]:
        z = C(); x = await z.pede("entrar", cod); await a.le()
        z.manda(lixo, tipo)
        ver("solta quem manda " + nome, await z.le() is None and await a.le() == {"t": "saiu", "id": x["id"]})
        await b.le(); await c.le()
    for o in (b, c):
        o.manda({"t": "ping", "c": 1}); await o.le()
    d = C(); await d.pede("entrar", cod); await a.le()
    x = await C().pede("entrar", cod); ver("sala cheia", x["t"] == "erro" and "cheia" in x["x"], x)
    d.w.transport.abort(); x = await a.le(); ver("queda avisa e libera a vaga", x["t"] == "saiu", x)
    await b.le(); await c.le()
    b.manda({"t": "ping", "c": 1}); await b.le(); c.manda({"t": "ping", "c": 1}); await c.le()
    await asyncio.sleep(1.2); b.manda({"t": "ping", "c": 1}); c.manda({"t": "ping", "c": 1}); await b.le(); await c.le()
    x = await b.le(2.0); ver("quem fica calado cai, e a sala fecha com quem criou", x == {"t": "fechou"} and await c.le() == {"t": "fechou"}, x)
    x = await C().pede("entrar", cod); ver("codigo fechado nao vale mais", x["t"] == "erro", x)
    z = C(); await z.pede("criar"); lixo = pedaco(0, b"x" * 60000)
    for _ in range(25):
        z.manda(lixo, 2)
    ver("solta quem manda demais", await z.le(3) is None and (z.r.at_eof() or z.r.exception() is not None))


if __name__ == "__main__":
    aqui = os.path.dirname(os.path.abspath(__file__))
    s = subprocess.Popen([sys.executable, os.path.join(aqui, "servidor.py")], env={**os.environ, "PORT": str(PORTA), "HOST": "127.0.0.1", "CALADO": "2"}, stdout=subprocess.PIPE)
    try:
        s.stdout.readline()
        asyncio.run(testes())
    finally:
        s.kill()
    print("FALHAS:", falhas)
    sys.exit(falhas)
