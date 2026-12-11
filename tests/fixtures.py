"""Independent fixtures: a valid one-pixel RGB PNG and literal business data."""
import struct
import zlib


def png(seed=0):
    def chunk(kind, data):
        return struct.pack('!I', len(data)) + kind + data + struct.pack('!I', zlib.crc32(kind + data))
    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('!2I5B', 1, 1, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(bytes([0, seed, 0, 0])))
            + chunk(b'IEND', b''))


def result(name='测试产品甲'):
    return {'document_type': '回购业务尽职调查表', 'institution': '测试机构',
            'signed_date': '', 'stamp_text': '', 'warnings': [],
            'products': [{'row_number': '1', 'product_name': name,
                          'scale_yi': '1.25', 'active_management': '是',
                          'actual_manager': '', 'investment_advisor': '无',
                          'holders_text': '委托人甲 25%', 'contact_name': '测试联系人',
                          'contact_phone': '010-00123456-009'}]}
