'''python -m unittest discover'''
import os
import sys
import unittest

sys.path.append(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))),
                             'server', 'util'))

import imdtabler  #pylint: disable=import-error

TABLE_HTML = '''<b>Warning:  Minimum separation for entered frequencies is 10MHz</b><br><br><table border="1" cellpadding="8">
  <tbody>
    <tr>
      <td align="center"></td>
      <td align="center"><b><i>5800</i></b></td>
      <td align="center"><b><i>5810</i></b></td>
      <td align="center"><b><i>6000</i></b></td>
    </tr>
    <tr>
      <td align="center"><b><i>5800</i></b></td>
      <td align="center"></td>
      <td align="center" title="5790 is 10MHz away from 5800" bgcolor="#FF9494">5790</td>
      <td align="center" title="5600 is 200MHz away from 5800">5600</td>
    </tr>
    <tr>
      <td align="center"><b><i>5810</i></b></td>
      <td align="center" title="5820 is 10MHz away from 5810" bgcolor="#FF9494">5820</td>
      <td align="center"></td>
      <td align="center" title="5620 is 180MHz away from 5800">5620</td>
    </tr>
    <tr>
      <td align="center"><b><i>6000</i></b></td>
      <td align="center" title="6200"></td>
      <td align="center" title="6190"></td>
      <td align="center"></td>
    </tr>
  </tbody>
</table>
<br>
IMD rating (100=best): 17<br><br>5790 is 10MHz away from 5800<br>
5820 is 10MHz away from 5810<br>
'''

class ImdTablerTest(unittest.TestCase):
    def test_rating(self):
        for freqs, rating in (([5658, 5695, 5760, 5800, 5880, 5917], 29),
                              ([5645, 5685, 5760, 5805, 5905, 5945], 67),
                              ([5658, 5695, 5732, 5769, 5806, 5843, 5880, 5917], -635),
                              ([5800, 5810, 5830], -43)):
            self.assertEqual(imdtabler.ImdTable(freqs).get_rating(), rating, freqs)

    def test_html(self):
        self.assertEqual(imdtabler.ImdTable([5800, 5810, 6000]).to_html(), TABLE_HTML)

    def test_no_warning(self):
        self.assertTrue(imdtabler.ImdTable([5658, 5695, 5760]).to_html().startswith('<table'))

if __name__ == '__main__':
    unittest.main()
