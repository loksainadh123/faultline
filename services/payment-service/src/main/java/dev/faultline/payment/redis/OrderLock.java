package dev.faultline.payment.redis;

import dev.faultline.payment.errors.TransientException;
import java.time.Duration;
import java.util.List;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.dao.DataAccessException;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.RedisScript;
import org.springframework.stereotype.Component;

/**
 * A short-lived Redis lock per order, so two consumers never work on the same order at the same
 * time (this happens when a partition moves to another instance while a slow payment is still
 * running).
 *
 * <p>The lock is an optimization, not the guarantee: if it expires mid-payment, the provider's
 * idempotency key still prevents a second charge and the UNIQUE(order_id) constraint still prevents
 * a second payment row. If Redis is down we stop processing (fail closed) rather than pay without
 * it: for money, pausing is the conservative choice, and the backlog drains once Redis is back.
 */
@Component
public class OrderLock {

    private static final Logger log = LoggerFactory.getLogger(OrderLock.class);

    // Delete the key only if it still holds our token: after an expiry another consumer may own
    // the lock, and a plain DEL would release their lock instead of ours.
    private static final RedisScript<Long> RELEASE =
            RedisScript.of(
                    """
                    if redis.call('get', KEYS[1]) == ARGV[1] then
                        return redis.call('del', KEYS[1])
                    end
                    return 0
                    """,
                    Long.class);

    private final StringRedisTemplate redis;
    private final Duration ttl;

    public OrderLock(StringRedisTemplate redis, @Value("${payments.lock-ttl}") Duration ttl) {
        this.redis = redis;
        this.ttl = ttl;
    }

    /** A held lock; closing it releases the lock. */
    public final class Held implements AutoCloseable {
        private final String key;
        private final String token;

        private Held(String key, String token) {
            this.key = key;
            this.token = token;
        }

        @Override
        public void close() {
            try {
                redis.execute(RELEASE, List.of(key), token);
            } catch (DataAccessException e) {
                // Not fatal: the lock expires on its own after the TTL.
                log.warn("could not release lock {}, it will expire after {}", key, ttl, e);
            }
        }
    }

    /**
     * @throws TransientException if another consumer holds the lock, or Redis is unavailable
     */
    public Held acquire(UUID orderId) {
        String key = "payment:lock:" + orderId;
        String token = UUID.randomUUID().toString();
        Boolean acquired;
        try {
            acquired = redis.opsForValue().setIfAbsent(key, token, ttl);
        } catch (DataAccessException e) {
            throw new TransientException("redis unavailable, not processing without the lock", e);
        }
        if (!Boolean.TRUE.equals(acquired)) {
            throw new TransientException("order " + orderId + " is being processed elsewhere");
        }
        return new Held(key, token);
    }
}
