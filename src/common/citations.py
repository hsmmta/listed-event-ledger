def quote_anchor(doc, start, end):
    return f"quote-{doc.encode('utf-8').hex()}-{start}-{end}"
