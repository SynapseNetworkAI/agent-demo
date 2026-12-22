import java.time.Duration;
import java.util.*;
import org.apache.kafka.clients.consumer.*;
import org.apache.kafka.clients.producer.*;
import org.apache.kafka.common.TopicPartition;
import org.apache.kafka.common.serialization.*;

public class KafkaDemo {
    static final String TOPIC = "orders-demo";
    public static void main(String[] args) throws Exception {
        Properties p = new Properties();
        p.put("bootstrap.servers", "localhost:9092");
        if (args.length == 0) throw new IllegalArgumentException("send | inventory | sms");
        if ("send".equals(args[0])) {
            try (var producer = new KafkaProducer<String,String>(
                    p, new StringSerializer(), new StringSerializer())) {
                var msg = new ProducerRecord<>(TOPIC, 0, "order-1001", "PAID");
                System.out.println(producer.send(msg).get());
            }
            return;
        }
        String group = args[0];
        p.put("group.id", group);
        p.put("enable.auto.commit", "false");
        p.put("auto.offset.reset", "earliest");
        p.put("max.poll.records", "1");
        boolean simulateFailure = group.equals("sms");
        try (var consumer = new KafkaConsumer<String,String>(
                p, new StringDeserializer(), new StringDeserializer())) {
            consumer.subscribe(List.of(TOPIC));
            while (true) {
                for (var r : consumer.poll(Duration.ofSeconds(1))) {
                    var tp = new TopicPartition(r.topic(), r.partition());
                    System.out.printf("%s %s offset=%d key=%s value=%s%n",
                            group, tp, r.offset(), r.key(), r.value());
                    try {
                        if (simulateFailure) {
                            simulateFailure = false;
                            throw new IllegalStateException("模拟短信服务首次超时");
                        }
                        System.out.println(group + " 处理成功");
                    } catch (IllegalStateException e) {
                        System.err.println(e.getMessage() + "，1 秒后重试");
                        consumer.seek(tp, r.offset());
                        Thread.sleep(1000);
                        continue;
                    }
                    consumer.commitSync(Map.of(tp, new OffsetAndMetadata(r.offset() + 1)));
                    System.out.println(group + " 已提交 " + (r.offset() + 1));
                }
            }
        }
    }
}
