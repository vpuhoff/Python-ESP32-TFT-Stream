package io.github.vpuhoff.displayhub;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.IOException;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;

/**
 * Находит компьютер, держит связь с ним и переподключается. Протокол описан в phone_server.py.
 * Методы Listener вызываются из рабочего потока.
 */
final class HubConnection {
    interface Listener {
        void onSearching();

        /** status: одно из состояний STATUS_* из phone_server.py. */
        void onStatus(String status, String computer);

        /** Показывает кадр; после показа нужно вызвать frameShown(). */
        void onFrame(byte[] jpeg, int length);

        /** Дальше пойдёт новый поток H.264 с таким размером кадра. */
        void onVideoStart(int width, int height);

        /** Очередной кадр H.264; после показа тоже нужно вызвать frameShown(). */
        void onVideoFrame(byte[] data, int length);
    }

    static final int DEFAULT_PORT = 8887;
    private static final int DISCOVERY_PORT = 8886;
    private static final byte[] DISCOVERY_REQUEST = "DISPLAYHUB?".getBytes(StandardCharsets.US_ASCII);
    private static final int PROTOCOL_VERSION = 1;
    private static final int CONNECT_TIMEOUT = 3000;
    private static final int DISCOVERY_TIMEOUT = 1500;
    private static final int SILENCE_TIMEOUT = 6000;
    private static final int RETRY_DELAY = 1500;
    private static final int RETRY_DELAY_OUTDATED = 30000;
    private static final int MAX_FRAME = 16 * 1024 * 1024;

    private static final class Host {
        final String address;
        final int port;
        final String name;

        Host(String address, int port, String name) {
            this.address = address;
            this.port = port;
            this.name = name;
        }
    }

    private static final class Message {
        final char type;
        final byte[] body;

        Message(char type, byte[] body) {
            this.type = type;
            this.body = body;
        }
    }

    private final String key;
    private final String deviceName;
    private final String manualAddress;
    private final Listener listener;
    private final Thread thread = new Thread(this::run, "Hub");
    private volatile boolean stopped;
    private volatile Socket socket;
    private volatile LinkedBlockingQueue<Message> outgoing;
    private int width;
    private int height;
    private byte[] buffer = new byte[256 * 1024];

    /** manualAddress: адрес или адрес:порт; пустая строка - искать компьютер в сети. */
    HubConnection(String key, String deviceName, String manualAddress, int width, int height, Listener listener) {
        this.key = key;
        this.deviceName = deviceName;
        this.manualAddress = manualAddress;
        this.width = width;
        this.height = height;
        this.listener = listener;
    }

    void start() {
        thread.start();
    }

    void stop() {
        stopped = true;
        thread.interrupt();
        final Socket current = socket;
        if (current != null) {
            // Закрывать сокет в главном потоке Android не даёт
            new Thread(() -> closeQuietly(current), "HubClose").start();
        }
    }

    void frameShown() {
        send('A', new byte[0]);
    }

    /** Сообщает компьютеру, какой декодер показывает видео. */
    void videoDecoder(String description) {
        send('I', description.getBytes(StandardCharsets.UTF_8));
    }

    /** Видео показать не получается, пусть компьютер шлёт JPEG. */
    void videoFailed(String reason) {
        String text = reason.substring(0, Math.min(reason.length(), 1000));  // ПК принимает до 4 КБ
        send('E', text.getBytes(StandardCharsets.UTF_8));
    }

    synchronized void resize(int newWidth, int newHeight) {
        if (newWidth == width && newHeight == height) {
            return;
        }
        width = newWidth;
        height = newHeight;
        send('R', sizeMessage(false));
    }

    static boolean isValidAddress(String text) {
        return parseAddress(text) != null;
    }

    private static Host parseAddress(String text) {
        String host = text.trim();
        int port = DEFAULT_PORT;
        int colon = host.indexOf(':');
        if (colon >= 0) {
            try {
                port = Integer.parseInt(host.substring(colon + 1));
            } catch (NumberFormatException e) {
                return null;
            }
            host = host.substring(0, colon);
        }
        if (host.isEmpty() || !host.matches("[A-Za-z0-9._-]+") || port < 1 || port > 65535) {
            return null;
        }
        return new Host(host, port, host);
    }

    private void send(char type, byte[] body) {
        LinkedBlockingQueue<Message> queue = outgoing;
        if (queue != null) {
            queue.offer(new Message(type, body));
        }
    }

    private synchronized byte[] sizeMessage(boolean hello) {
        try {
            JSONObject json = new JSONObject().put("width", width).put("height", height);
            if (hello) {
                json.put("version", PROTOCOL_VERSION).put("key", key).put("name", deviceName)
                        .put("codecs", new JSONArray().put("h264"));
            }
            return json.toString().getBytes(StandardCharsets.UTF_8);
        } catch (JSONException e) {
            throw new IllegalStateException(e);
        }
    }

    private void run() {
        while (!stopped) {
            listener.onSearching();
            String status = null;
            try {
                Host host = manualAddress.isEmpty() ? discover() : parseAddress(manualAddress);
                if (host != null) {
                    status = session(host);
                }
            } catch (IOException | JSONException e) {
                // Связь пропала или компьютер выключен: пробуем снова
            }
            if ("rejected".equals(status)) {
                return;  // снова просить разрешения будем, только если приложение откроют заново
            }
            try {
                Thread.sleep("outdated".equals(status) ? RETRY_DELAY_OUTDATED : RETRY_DELAY);
            } catch (InterruptedException e) {
                return;
            }
        }
    }

    /** Возвращает первый откликнувшийся компьютер или null. */
    private Host discover() throws IOException {
        try (DatagramSocket udp = new DatagramSocket()) {
            udp.setBroadcast(true);
            for (InetAddress address : broadcastAddresses()) {
                try {
                    udp.send(new DatagramPacket(DISCOVERY_REQUEST, DISCOVERY_REQUEST.length, address, DISCOVERY_PORT));
                } catch (IOException e) {
                    // Через этот сетевой интерфейс отправить нельзя, остаются другие
                }
            }
            long deadline = System.nanoTime() + DISCOVERY_TIMEOUT * 1_000_000L;
            DatagramPacket reply = new DatagramPacket(new byte[1024], 1024);
            while (!stopped) {
                int left = (int) ((deadline - System.nanoTime()) / 1_000_000L);
                if (left <= 0) {
                    return null;
                }
                udp.setSoTimeout(left);
                try {
                    reply.setLength(1024);
                    udp.receive(reply);
                    JSONObject json = new JSONObject(
                            new String(reply.getData(), 0, reply.getLength(), StandardCharsets.UTF_8));
                    if ("displayhub".equals(json.optString("app"))) {
                        String address = reply.getAddress().getHostAddress();
                        return new Host(address, json.getInt("port"), json.optString("name", address));
                    }
                } catch (SocketTimeoutException e) {
                    return null;
                } catch (JSONException e) {
                    // Чужой пакет
                }
            }
        }
        return null;
    }

    private static List<InetAddress> broadcastAddresses() throws IOException {
        List<InetAddress> result = new ArrayList<>();
        for (NetworkInterface network : Collections.list(NetworkInterface.getNetworkInterfaces())) {
            if (!network.isUp() || network.isLoopback()) {
                continue;
            }
            for (InterfaceAddress address : network.getInterfaceAddresses()) {
                if (address.getAddress() instanceof Inet4Address && address.getBroadcast() != null) {
                    result.add(address.getBroadcast());
                }
            }
        }
        result.add(InetAddress.getByName("255.255.255.255"));
        return result;
    }

    /** Работает, пока есть связь. Возвращает последнее состояние, присланное компьютером. */
    private String session(Host host) throws IOException, JSONException {
        String status = null;
        Thread writer = null;
        try (Socket current = new Socket()) {
            socket = current;
            if (stopped) {
                return null;
            }
            current.setTcpNoDelay(true);
            current.connect(new InetSocketAddress(host.address, host.port), CONNECT_TIMEOUT);
            current.setSoTimeout(SILENCE_TIMEOUT);
            LinkedBlockingQueue<Message> queue = new LinkedBlockingQueue<>();
            queue.offer(new Message('H', sizeMessage(true)));
            outgoing = queue;
            writer = new Thread(() -> write(current, queue), "HubWriter");
            writer.start();

            DataInputStream input = new DataInputStream(new BufferedInputStream(current.getInputStream(), 64 * 1024));
            while (!stopped) {
                int type = input.readUnsignedByte();
                int length = input.readInt();
                if (length < 0 || length > MAX_FRAME) {
                    throw new IOException("Недопустимая длина сообщения");
                }
                if (buffer.length < length) {
                    buffer = new byte[length + length / 2];
                }
                input.readFully(buffer, 0, length);
                if (type == 'F') {
                    listener.onFrame(buffer, length);
                } else if (type == 'V') {
                    listener.onVideoFrame(buffer, length);
                } else if (type == 'C') {
                    JSONObject video = new JSONObject(new String(buffer, 0, length, StandardCharsets.UTF_8));
                    listener.onVideoStart(video.getInt("width"), video.getInt("height"));
                } else if (type == 'S') {
                    status = new JSONObject(new String(buffer, 0, length, StandardCharsets.UTF_8)).getString("status");
                    listener.onStatus(status, host.name);
                }
            }
        } catch (IOException e) {
            if (status == null) {
                throw e;
            }
        } finally {
            outgoing = null;
            socket = null;
            if (writer != null) {
                writer.interrupt();
            }
        }
        return status;
    }

    /** Отправляет сообщения из очереди, а раз в секунду - знак, что телефон на связи. */
    private static void write(Socket socket, LinkedBlockingQueue<Message> queue) {
        try {
            DataOutputStream output = new DataOutputStream(new BufferedOutputStream(socket.getOutputStream()));
            long nextPing = System.nanoTime();
            while (!Thread.currentThread().isInterrupted()) {
                long left = nextPing - System.nanoTime();
                Message message = queue.poll(Math.max(0, left), TimeUnit.NANOSECONDS);
                if (message == null) {
                    message = new Message('P', new byte[0]);
                    nextPing = System.nanoTime() + 1_000_000_000L;
                }
                output.writeByte(message.type);
                output.writeInt(message.body.length);
                output.write(message.body);
                output.flush();
            }
        } catch (IOException e) {
            closeQuietly(socket);  // чтобы и чтение сразу узнало об обрыве
        } catch (InterruptedException e) {
            // Сеанс закончен
        }
    }

    private static void closeQuietly(Socket socket) {
        try {
            socket.close();
        } catch (IOException e) {
            // Уже закрыт
        }
    }
}
