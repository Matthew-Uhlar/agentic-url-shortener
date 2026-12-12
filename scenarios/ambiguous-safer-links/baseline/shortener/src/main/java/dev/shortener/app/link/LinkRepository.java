package dev.shortener.app.link;

import java.sql.ResultSet;
import java.sql.SQLException;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.Optional;

import org.springframework.dao.DuplicateKeyException;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Repository;

/** JDBC access to the {@code links} table. */
@Repository
public class LinkRepository {

    private final JdbcClient jdbc;

    public LinkRepository(JdbcClient jdbc) {
        this.jdbc = jdbc;
    }

    /**
     * Inserts a link.
     *
     * @throws DuplicateKeyException if {@code code} is already taken
     */
    public Link insert(String code, String url, Instant createdAt) {
        long id = jdbc.sql("INSERT INTO links (code, url, created_at) VALUES (:code, :url, :createdAt) RETURNING id")
                .param("code", code)
                .param("url", url)
                .param("createdAt", OffsetDateTime.ofInstant(createdAt, ZoneOffset.UTC))
                .query(Long.class)
                .single();
        return new Link(id, code, url, createdAt);
    }

    public Optional<Link> findByCode(String code) {
        return jdbc.sql("SELECT id, code, url, created_at FROM links WHERE code = :code")
                .param("code", code)
                .query(LinkRepository::mapRow)
                .optional();
    }

    private static Link mapRow(ResultSet rs, int rowNum) throws SQLException {
        return new Link(
                rs.getLong("id"),
                rs.getString("code"),
                rs.getString("url"),
                rs.getObject("created_at", OffsetDateTime.class).toInstant());
    }
}
