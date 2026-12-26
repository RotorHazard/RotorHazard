# IMDTabler:  Generates tables of frequency values for intermodulation distortion (IMD)
#  (Python version of https://github.com/ethomas997/IMDTabler)

VERSION_STR = "IMDTabler Version 1.4"

MIN_DISP_FREQ = 5100
MAX_DISP_FREQ = 6099
MIN_FREQ_SEP = 35  # minimum frequency separation for warning
RATING_MAX_VALUE = 100  # top value for ratings
RATING_DIFF_LIMIT = 35  # difference values below this lower the rating and have a colored cell
MAX_DIFF_VALUE = MAX_DISP_FREQ * 2  # initial value when finding minimum differences

class ImdTable:
    '''Table of the IMD values for the given list of frequencies (integers)'''

    def __init__(self, freqs):
        self.freqs = freqs
        self._nearest = {}  # nearest frequency for each IMD value

    def _is_shown(self, row, col):
        return row != col and MIN_DISP_FREQ <= self._imd_value(row, col) <= MAX_DISP_FREQ

    def _imd_value(self, row, col):
        return self.freqs[row] * 2 - self.freqs[col]

    # returns the frequency nearest to the given IMD value (the first one if there is more than one)
    def _nearest_freq(self, value):
        if value not in self._nearest:
            nearest = min(self.freqs, key=lambda freq: abs(value - freq))
            self._nearest[value] = nearest if abs(value - nearest) < MAX_DIFF_VALUE else self.freqs[0]
        return self._nearest[value]

    # returns the (IMD value, difference from nearest frequency, nearest frequency) of each cell that shows a value, by row
    def _shown_cells(self):
        for row in range(len(self.freqs)):
            cells = {}
            for col in range(len(self.freqs)):
                if self._is_shown(row, col):
                    value = self._imd_value(row, col)
                    nearest = self._nearest_freq(value)
                    cells[col] = (value, abs(value - nearest), nearest)
            yield row, cells

    def get_rating(self):
        '''Returns the IMD rating (100 is best)'''
        total = sum((RATING_DIFF_LIMIT - diff) ** 2 for _, cells in self._shown_cells()
                    for _, diff, _ in cells.values() if diff < RATING_DIFF_LIMIT)
        return RATING_MAX_VALUE - total // 5 // len(self.freqs)

    def get_min_separation(self):
        '''Returns the smallest difference between any two of the frequencies'''
        freqs = sorted(self.freqs)
        return min([val2 - val1 for val1, val2 in zip(freqs, freqs[1:])] + [MAX_DIFF_VALUE])

    @staticmethod
    def _info_str(value, diff, nearest):
        return "{} is {}MHz away from {}".format(value, diff, nearest)

    # returns the background color for a difference value (lower is more red), or None if not colored
    @staticmethod
    def _color_str(diff):
        if diff >= RATING_DIFF_LIMIT:
            return None
        return "#FF" + "{:02x}".format(255 - (RATING_DIFF_LIMIT - diff) * 150 // RATING_DIFF_LIMIT) * 2

    @staticmethod
    def _header_cell_html(freq):
        return '<td align="center"><b><i>{}</i></b></td>'.format(freq)

    @classmethod
    def _value_cell_html(cls, value, diff, nearest):
        color_str = cls._color_str(diff)
        return '<td align="center" title="{}"{}>{}</td>'.format(cls._info_str(value, diff, nearest),
                                        ' bgcolor="{}"'.format(color_str) if color_str else '', value)

    # returns a cell with nothing shown in it (other than the value, if not zero, when the mouse is over it)
    @staticmethod
    def _blank_cell_html(value=0):
        return '<td align="center"{}></td>'.format(' title="{}"'.format(value) if value else '')

    @staticmethod
    def _row_html(cells):
        return "    <tr>\n" + "".join("      {}\n".format(cell) for cell in cells) + "    </tr>\n"

    def to_html(self):
        '''Returns the table as HTML, followed by the rating and a line for each colored cell'''
        parts = []
        separation = self.get_min_separation()
        if separation < MIN_FREQ_SEP:
            parts.append("<b>Warning:  Minimum separation for entered frequencies is {}MHz</b><br><br>".format(separation))
        parts.append('<table border="1" cellpadding="8">\n  <tbody>\n')
        parts.append(self._row_html([self._blank_cell_html()] + [self._header_cell_html(freq) for freq in self.freqs]))
        info_lines = []
        for row, cells in self._shown_cells():
            row_cells = [self._header_cell_html(self.freqs[row])]
            for col in range(len(self.freqs)):
                if col in cells:
                    row_cells.append(self._value_cell_html(*cells[col]))
                    if cells[col][1] < RATING_DIFF_LIMIT:
                        info_lines.append(self._info_str(*cells[col]) + "<br>\n")
                else:
                    row_cells.append(self._blank_cell_html(self._imd_value(row, col) if row != col else 0))
            parts.append(self._row_html(row_cells))
        parts.append("  </tbody>\n</table>\n<br>\n")
        parts.append("IMD rating ({}=best): {}<br><br>".format(RATING_MAX_VALUE, self.get_rating()))
        return "".join(parts + info_lines)
